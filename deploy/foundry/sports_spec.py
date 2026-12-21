"""Contrat réduit aux six GET autorisés. Aucune clé dans le contrat."""

ORIGIN = "https://nba-moa-sven.azurewebsites.net"
ROLES = {
    "schedule": "List NBA games by New York day without scores.",
    "scores": "Get the final scoreboard for an ESPN game.",
    "stats": "Get player points from the final ESPN box score.",
    "news": "Get the match recap headline.",
    "injuries": "Get reported non-coaching DNP reasons, not current injury reports.",
    "social": "Locate an archived post-game discussion for both teams.",
}


def definition():
    paths = {}
    for role, description in ROLES.items():
        fields = ["day"] if role == "schedule" else ["day", "event"]
        paths["/api/sports/" + role] = {
            "get": {
                "operationId": role,
                "description": description,
                "parameters": [
                    {
                        "name": key,
                        "in": "query",
                        "required": True,
                        "schema": {"type": "string"},
                    }
                    for key in fields
                ],
                "responses": {
                    "200": {
                        "description": "Time-stamped evidence",
                        "content": {"application/json": {"schema": {"type": "object"}}},
                    }
                },
            }
        }
    return {
        "openapi": "3.0.3",
        "info": {"title": "NBA sports", "version": "2.0.0"},
        "servers": [{"url": ORIGIN}],
        "components": {
            "securitySchemes": {
                "sportsKey": {"type": "apiKey", "in": "header", "name": "x-nba-tools"}
            }
        },
        "security": [{"sportsKey": []}],
        "paths": paths,
    }
