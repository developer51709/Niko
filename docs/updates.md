# Updating an install

Niko runs from a git checkout under the supervisor (`src/supervisor.py`). The
`niko update` command pulls the checkout and reloads it without dropping HTTP:
the site keeps answering while the bot restarts in place.

## What `niko update` does

1. Runs `git pull --ff-only` in the checkout. `--no-pull` skips this.
2. Asks the running supervisor for an update over its local control socket,
   `data/run/supervisor.sock`. The socket is a Unix socket with mode `0600`, so
   only the account that runs Niko can use it.
3. The supervisor posts to `/api/updates/restart` on the bot child, with the
   per-run `NIKO_INTERNAL_TOKEN` in `X-Supervisor-Token`. A request from
   anywhere else gets `404`.
4. If the database runs under `--split-db`, the supervisor stops and replaces
   that child first and waits until the new database child reports ready. The
   bot handoff starts only after the database is ready again, so the new image
   never attaches to the old database child or loads cogs during the gap.
5. The bot child replaces its own process image
   (`src/utils/runtime/handoff.py`). It passes its open listening socket to the
   new image as `NIKO_RESTART_FD`, so **the port never closes**: connections
   queue until the new image adopts the socket, a second or so after its
   imports finish.
6. Every other child the supervisor runs (the dashboard under `--split-web`)
   has no handoff, so the supervisor stops and starts it again after the same
   delay. It loads the pulled code that way. The dashboard and public listener
   keep serving while it comes back.

Commands go unanswered for the few seconds the new image takes to boot and
connect to Discord; HTTP is not interrupted. `data/updates/handoff.json`
records the pid, port and state (`restarting`, `restarted`, `failed`) of the
last restart.

## Commands

```bash
niko update                 # pull, then reload
niko update --no-pull       # reload the checkout as it is
niko update --delay 5       # wait five seconds before the restart
niko update --help
```

The command prints the commit it moved from and to, then the supervisor's
answer. Three cases are worth knowing:

- **Niko is not running.** The pull still happens and the command says so. The
  new code loads at the next `niko service start`.
- **There is no control socket.** The supervisor is not up, so the command
  fails rather than reload nothing. `niko service status` says why.
- **The bot is not ready.** The supervisor refuses the update and the bot keeps
  running the code it has. Try again once `/ready` answers.

`niko service restart` stops and starts the supervisor. It loads the same code
but drops the listening socket while it does, so keep it for changes `niko
update` cannot apply (below) and for recovery.

## What a reload covers

A reload starts the children again from the files on disk, so every Python
module under `src/` runs its new version.

It does not cover:

- **Dependencies.** `niko update` does not install anything. After a pull that
  changes `requirements.txt`, install them in the checkout's environment
  (`.venv/bin/pip install -r requirements.txt`) before the restart, or the new
  code may fail its imports.
- **The supervisor itself.** `src/supervisor.py` is running the update; it is
  not replaced by it. A change there needs `niko service restart`.
- **The installed `niko` command.** It is rendered from `service/cli/bin/niko`
  when it is installed. Re-run `service/update.sh` after that file changes.
- **A failed boot.** There is no automatic rollback: if the new code cannot
  boot, the site stays down until the checkout is fixed. Read
  `niko service logs` and `data/updates/handoff.json` first.
- **An ephemeral filesystem.** On a host that recreates the container (Render,
  for example), a pull is lost the next time the platform deploys. Use a normal
  deploy for anything that has to survive, and keep `niko update` for fixes
  that cannot wait.

## Regenerating the environment file

`niko env-regen` rebuilds the bot's `src/.env` from `env.example`:

```bash
niko env-regen
```

- Every value already set is carried over exactly as written, including values
  that contain `=`, `#` or spaces.
- Settings that `env.example` lists and the old file does not get the example
  value, so a new option appears with its default.
- Settings the old file has and `env.example` no longer lists are kept, at the
  end under a comment, so a value only this install uses is never lost.
- The previous file is saved outside the checkout, as
  `$NIKO_STATE_DIR/env.<date>-<time>.bak`, with mode `600`.
- If the result would be identical, the file is left alone.

Run `niko service restart` afterwards so the new file is read. `niko edit-env`
still opens the file in `$EDITOR` for one-off changes.
