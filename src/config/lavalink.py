"""Static Lavalink candidates — the committed node pool.

This file is the only public node source: no remote list is fetched at
runtime, so what ships here is exactly what the bot probes. Private nodes the
owner adds in the dashboard are stored in the music database instead and are
always preferred over these.

Every entry is health-checked before it is handed to Wavelink.  Public nodes
can disappear or change credentials, so keeping this list comprehensive and
easy to replace is intentional.

Last reviewed: 2027-01-02 against DarrenOfficial/lavalink-list (AjieDev API),
CrateHost, MuzesLavalinkList, Stackryze, Titanx, Nazha, HeavenCloud, MyElixir,
Egglord docs and Riffy resources.  Each node was checked for a v4 REST response,
a working websocket "ready" handshake, search results and current uptime.
Dead, slow, v3-only and never-ready nodes were removed (TriniumHost, Jirayu,
Kasawa, G3V, VexaNode, NexCloud, nazha.online, nazha.bond and old regional
Serenetia endpoints).
"""

LAVALINK_NODES: list[dict] = [
    # ── Verified fast / low-load nodes ─────────────────────────────────
    # CrateHost official (Europe/Global): fastest probe, stable uptime.
    {"host": "lavalink-free.cratehost.in", "port": 443, "password": "https://cratehost.in", "secure": True, "version": "v4"},
    # Vinster (India): fast handshake and search, healthy load.
    {"host": "freelavalinkvinster.in", "port": 443, "password": "youshallnotpass", "secure": True, "version": "v4"},
    # GDjkhp (NodeLink v4-compatible): low player count, steady connection.
    {"host": "nodelink.gdjkhp.com", "port": 443, "password": "youshallnotpasss", "secure": True, "version": "v4"},

    # ── High-uptime fallbacks ──────────────────────────────────────────
    # Serenetia (Global): ~99.5% 7-day uptime.
    {"host": "lavalinkv4.serenetia.com", "port": 443, "password": "https://seretia.link/discord", "secure": True, "version": "v4"},
    {"host": "lavalinkv4.serenetia.com", "port": 80, "password": "https://seretia.link/discord", "secure": False, "version": "v4"},
    # MilloHost (Southeast Asia): ~99.9% 7-day uptime, 15+ days online, busy.
    {"host": "lava-v4.millohost.my.id", "port": 443, "password": "https://discord.gg/mjS5J2K3ep", "secure": True, "version": "v4"},
]
