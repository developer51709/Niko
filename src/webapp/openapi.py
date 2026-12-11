"""The OpenAPI document for the versioned developer API.

It is written beside the routes it describes (``routes/developer_routes.py``)
and served at ``/api/v1/openapi.json`` on every host and at
``/v1/openapi.json`` on the API host, so a client finds the spec at the same
prefix it calls. The server list carries both forms: the API host's own origin
and the site's ``/api`` prefix, so ``/v1/...`` here resolves to
``https://api.<domain>/v1/...`` and to ``https://<domain>/api/v1/...``.

Only the documented surface is listed. Endpoints that need an application-bound
key (warnings, blacklist) say so in their description, and the schemas stay
loose where a route returns a stored record unchanged, so the document cannot
drift into claiming fields the API does not send.
"""

from __future__ import annotations

from . import config

_PAGES = {
    "page": {"type": "integer"},
    "page_size": {"type": "integer"},
    "total": {"type": "integer"},
    "pages": {"type": "integer"},
}

_STATUS_TEXT = {
    400: "The request is malformed.",
    401: "The key is missing, unknown, or revoked.",
    403: "The key is valid but lacks the endpoint's scope.",
    404: "The record, guild, or user does not exist.",
    429: "The key is over its rate limit.",
    503: "A backend is temporarily unavailable; retry later.",
}


def _json(schema: str | None = None) -> dict:
    if schema is None:
        return {}
    return {"schema": {"$ref": f"#/components/schemas/{schema}"}}


def _response(description: str, schema: str | None = None) -> dict:
    body = _json(schema)
    if not body:
        return {"description": description}
    return {"description": description, "content": {"application/json": body}}


def _op(
    summary: str,
    scope: str,
    responses: dict,
    *,
    parameters: list[dict] | None = None,
    body: dict | None = None,
    errors: tuple[int, ...] = (400, 401, 403, 404, 429, 503),
) -> dict:
    operation = {
        "summary": summary,
        "description": (
            f"Required scope: `{scope}`. Send the key as "
            "`Authorization: Bearer <key>` or `X-API-Key: <key>`."
        ),
        "tags": ["v1"],
        "security": [{"bearerAuth": []}, {"apiKeyAuth": []}],
        "responses": {
            **responses,
            **{str(code): _response(_STATUS_TEXT[code], "Error") for code in errors},
        },
    }
    if parameters:
        operation["parameters"] = parameters
    if body is not None:
        operation["requestBody"] = body
    return operation


def _id_param(name: str, what: str) -> dict:
    return {
        "name": name,
        "in": "path",
        "required": True,
        "description": f"{what} as a decimal Discord snowflake.",
        "schema": {"type": "string", "pattern": "^[0-9]{1,22}$"},
    }


def _paging(default_size: int, max_size: int) -> list[dict]:
    return [
        {
            "name": "page",
            "in": "query",
            "description": "Page number, starting at 1.",
            "schema": {"type": "integer", "minimum": 1, "default": 1},
        },
        {
            "name": "page_size",
            "in": "query",
            "description": f"Rows per page, at most {max_size}.",
            "schema": {
                "type": "integer",
                "minimum": 1,
                "maximum": max_size,
                "default": default_size,
            },
        },
    ]


def _json_body(properties: dict, required: list[str]) -> dict:
    return {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"type": "object", "required": required, "properties": properties}
            }
        },
    }


def paths() -> dict:
    """Every documented v1 path, in the API host's own form."""
    guild = _id_param("guild_id", "Guild")
    user = _id_param("user_id", "User")
    member_warns = [_id_param("guild_id", "Guild"), _id_param("user_id", "User")]

    return {
        "/v1/economy/leaderboard": {
            "get": _op(
                "Global economy leaderboard",
                "economy:read",
                {"200": _response("One page of the leaderboard.", "EconomyLeaderboard")},
                parameters=_paging(20, 100),
            )
        },
        "/v1/guilds/{guild_id}/levels": {
            "get": _op(
                "Server leveling leaderboard",
                "levels:read",
                {"200": _response("The guild, its leveling setting, and one page of members.", "GuildLevels")},
                parameters=[guild] + _paging(25, 100),
            )
        },
        "/v1/levels/{guild_id}": {
            "get": _op(
                "Alias of /v1/guilds/{guild_id}/levels",
                "levels:read",
                {"200": _response("The same document as the guild levels path.", "GuildLevels")},
                parameters=[guild] + _paging(25, 100),
            )
        },
        "/v1/users/{user_id}": {
            "get": _op(
                "Discord profile for one user ID",
                "users:read",
                {"200": _response("The profile Niko sees.", "UserProfile")},
                parameters=[user],
            )
        },
        "/v1/users/{user_id}/economy": {
            "get": _op(
                "One user's economy profile",
                "economy:read",
                {"200": _response("Balances, level, and the privacy flag.", "UserEconomy")},
                parameters=[user],
            )
        },
        "/v1/guilds/{guild_id}/members/{user_id}/level": {
            "get": _op(
                "One member's XP and level",
                "levels:read",
                {"200": _response("The member's level; a member with no row reads 0/0.", "MemberLevel")},
                parameters=member_warns,
            ),
            "put": _op(
                "Replace one member's XP and level",
                "levels:write",
                {"200": _response("The stored level.", "MemberLevel")},
                parameters=member_warns,
                body=_json_body(
                    {
                        "xp": {"type": "integer", "minimum": 0},
                        "level": {"type": "integer", "minimum": 0},
                    },
                    ["xp", "level"],
                ),
            ),
        },
        "/v1/guilds/{guild_id}/warns": {
            "get": _op(
                "Guild warning cases",
                "warns:read",
                {"200": _response("One page of cases. Needs an application-bound key.", "WarnList")},
                parameters=[
                    guild,
                    {
                        "name": "user_id",
                        "in": "query",
                        "description": "Only this member's cases.",
                        "schema": {"type": "string", "pattern": "^[0-9]{1,22}$"},
                    },
                ]
                + _paging(100, 500),
            )
        },
        "/v1/guilds/{guild_id}/members/{user_id}/warns": {
            "get": _op(
                "All warning cases for one member",
                "warns:read",
                {"200": _response("The member's cases.", "WarnList")},
                parameters=member_warns,
            ),
            "post": _op(
                "Create a warning case",
                "warns:write",
                {"201": _response("The case, with the application's bot recorded as its source.", "WarnCreated")},
                parameters=member_warns,
                body=_json_body(
                    {
                        "reason": {"type": "string", "minLength": 1, "maxLength": 1000},
                        "moderator_id": {"type": "string", "pattern": "^[0-9]{1,22}$"},
                    },
                    ["reason"],
                ),
            ),
            "delete": _op(
                "Clear all warning cases for one member",
                "warns:write",
                {"200": _response("How many cases were removed.")},
                parameters=member_warns,
            ),
        },
        "/v1/guilds/{guild_id}/warns/{warn_id}": {
            "delete": _op(
                "Delete one warning case",
                "warns:write",
                {"200": _response("The case was removed.")},
                parameters=[guild, _id_param("warn_id", "Case")],
            )
        },
        "/v1/blacklist": {
            "get": _op(
                "Blacklist records",
                "blacklist:read",
                {"200": _response("Users, guilds, or both. Needs an application-bound key.", "Blacklist")},
                parameters=[
                    {
                        "name": "type",
                        "in": "query",
                        "description": "Which records to return.",
                        "schema": {"type": "string", "enum": ["all", "users", "guilds"], "default": "all"},
                    }
                ],
            ),
            "post": _op(
                "Add or remove a blacklist entry",
                "blacklist:write",
                {"200": _response("The entry was stored or removed.")},
                body=_json_body(
                    {
                        "type": {"type": "string", "enum": ["user", "guild"]},
                        "action": {"type": "string", "enum": ["add", "remove"]},
                        "id": {"type": "string", "pattern": "^[0-9]{1,22}$"},
                        "reason": {
                            "type": "string",
                            "maxLength": 1000,
                            "description": "Required when adding an entry.",
                        },
                    },
                    ["type", "action", "id"],
                ),
            ),
        },
    }


def _warn_case() -> dict:
    return {"$ref": "#/components/schemas/WarningCase"}


def _blacklist_entry() -> dict:
    return {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "reason": {"type": ["string", "null"]},
            "added_by": {"type": ["string", "null"]},
            "timestamp": {"type": ["string", "null"]},
            "expires_at": {"type": ["string", "null"]},
        },
        "required": ["id"],
    }


def _rank_entry(*extra: str) -> dict:
    properties = {
        "key": {"type": "string"},
        "rank": {"type": "integer"},
        "username": {"type": ["string", "null"]},
        "display_name": {"type": ["string", "null"]},
        "avatar_url": {"type": ["string", "null"]},
    }
    for name in extra:
        properties[name] = {"type": "string"} if name == "user_id" else {"type": "number"}
    return {"type": "object", "properties": properties, "required": ["key", "rank"]}


def _schemas() -> dict:
    return {
        "Error": {
            "type": "object",
            "description": "Every API failure has this shape.",
            "properties": {
                "error": {"type": "string", "description": "What went wrong."},
                "code": {"type": "string", "description": "A stable machine-readable code."},
                "docs": {"type": "string", "description": "The page that explains this endpoint."},
            },
            "required": ["error", "code"],
        },
        "EconomyLeaderboard": {
            "type": "object",
            "properties": {
                "entries": {
                    "type": "array",
                    "items": {
                        "allOf": [
                            _rank_entry("user_id", "net_worth", "private"),
                        ],
                        "additionalProperties": True,
                    },
                },
                **_PAGES,
            },
            "required": ["entries", "page", "page_size", "total", "pages"],
        },
        "GuildLevels": {
            "type": "object",
            "properties": {
                "guild": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "name": {"type": "string"},
                        "icon_url": {"type": ["string", "null"]},
                        "member_count": {"type": "integer"},
                    },
                    "required": ["id", "name"],
                },
                "leveling_enabled": {"type": "boolean"},
                "entries": {
                    "type": "array",
                    "items": {
                        "allOf": [_rank_entry("user_id", "level", "xp", "xp_for_next")],
                        "additionalProperties": True,
                    },
                },
                **_PAGES,
            },
            "required": ["guild", "leveling_enabled", "entries"],
        },
        "UserProfile": {
            "type": "object",
            "properties": {
                "user": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "username": {"type": ["string", "null"]},
                        "display_name": {"type": ["string", "null"]},
                        "avatar_url": {"type": ["string", "null"]},
                    },
                    "required": ["id"],
                    "additionalProperties": True,
                }
            },
            "required": ["user"],
        },
        "UserEconomy": {
            "type": "object",
            "properties": {
                "user_id": {"type": "string"},
                "balance": {"type": "number"},
                "bank": {"type": "number"},
                "net_worth": {"type": "number"},
                "level": {"type": "integer"},
                "job": {"type": ["string", "null"]},
                "daily_streak": {"type": "integer"},
                "achievements": {"type": "integer"},
                "total_earned": {"type": "number"},
                "leaderboard_private": {"type": "boolean"},
            },
            "required": ["user_id", "balance", "bank", "net_worth"],
        },
        "MemberLevel": {
            "type": "object",
            "properties": {
                "guild_id": {"type": "string"},
                "user_id": {"type": "string"},
                "xp": {"type": "integer"},
                "level": {"type": "integer"},
                "xp_for_next": {"type": "integer"},
            },
            "required": ["guild_id", "user_id", "xp", "level"],
        },
        "WarningCase": {
            "type": "object",
            "description": "A stored case. Fields follow the bot's warning record.",
            "properties": {
                "id": {"type": ["string", "number"]},
                "guild_id": {"type": ["string", "number"]},
                "user_id": {"type": ["string", "number"]},
                "moderator_id": {"type": ["string", "number", "null"]},
                "reason": {"type": "string"},
                "source_bot_id": {"type": ["string", "number", "null"]},
            },
            "additionalProperties": True,
        },
        "WarnList": {
            "type": "object",
            "properties": {
                "guild_id": {"type": "string"},
                "warns": {"type": "array", "items": _warn_case()},
                **_PAGES,
            },
            "required": ["guild_id", "warns"],
        },
        "WarnCreated": {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}, "warn": _warn_case()},
            "required": ["ok", "warn"],
        },
        "Blacklist": {
            "type": "object",
            "properties": {
                "users": {"type": "array", "items": _blacklist_entry()},
                "guilds": {"type": "array", "items": _blacklist_entry()},
            },
        },
    }


def servers() -> list[dict]:
    """Where the paths above live: the API host, then the site's /api prefix."""
    origin = config.canonical_origin()
    host = config.public_domain()
    entries: list[dict] = []
    if origin and config.SUBDOMAIN_ROUTING and host:
        scheme = origin.split("://", 1)[0]
        entries.append(
            {
                "url": f"{scheme}://{config.API_SUBDOMAIN}.{host}",
                "description": "Developer API host",
            }
        )
    entries.append(
        {
            "url": f"{origin}/api" if origin else "/api",
            "description": "Site API prefix; the same paths with /api before them",
        }
    )
    return entries


def document() -> dict:
    """The whole OpenAPI 3.1 document."""
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Niko developer API",
            "version": "1.0.0",
            "summary": "Read the data behind Niko's economy, leveling, warnings, and blacklist.",
            "description": (
                "Every endpoint needs a developer key with the listed scope. "
                "Keys are invite-only: read the developer pages for how to apply. "
                "The version is in the path, and breaking changes use a new version "
                "with a migration window."
            ),
            "license": {"name": "All rights reserved"},
        },
        "servers": servers(),
        "tags": [{"name": "v1", "description": "The current versioned developer API."}],
        "paths": paths(),
        "components": {
            "securitySchemes": {
                "bearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "The developer API key as the bearer token.",
                },
                "apiKeyAuth": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-API-Key",
                    "description": "The same key in its own header.",
                },
            },
            "schemas": _schemas(),
        },
    }
