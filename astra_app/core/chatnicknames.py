import re
from enum import StrEnum
from urllib.parse import urlparse

from django.conf import settings

from core.ipa_user_attrs import _split_list_field
from core.views_utils import _normalize_str


class ChatScheme(StrEnum):
    mattermost = "mattermost"
    irc = "irc"
    matrix = "matrix"


_IRC_NICK_RE = re.compile(r"^[a-z_\[\]\\^{}|`-][a-z0-9_\[\]\\^{}|`-]*$", re.IGNORECASE)
_IRC_CHANNEL_RE = re.compile(r"^#[^\s,]{1,63}$")
_MATRIX_LOCALPART_RE = re.compile(r"^[a-z0-9.=_/-]+$", re.IGNORECASE)
_MATTERMOST_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$", re.IGNORECASE)
_MATTERMOST_TEAM_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$", re.IGNORECASE)
_MATTERMOST_CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$", re.IGNORECASE)
_SERVER_RE = re.compile(r"^[a-z0-9][a-z0-9.-]*(:[0-9]+)?$", re.IGNORECASE)


def _get_default_server(scheme: ChatScheme) -> str | None:
    networks = settings.CHAT_NETWORKS
    if not isinstance(networks, dict):
        return None

    network = networks.get(str(scheme))
    if not isinstance(network, dict):
        return None

    default_server = network.get("default_server")
    return default_server if isinstance(default_server, str) and default_server else None


def _get_default_team() -> str | None:
    networks = settings.CHAT_NETWORKS
    if not isinstance(networks, dict):
        return None

    network = networks.get(str(ChatScheme.mattermost))
    if not isinstance(network, dict):
        return None

    default_team = network.get("default_team")
    return default_team if isinstance(default_team, str) and default_team else None


def _validate_channel_name(*, scheme: ChatScheme, channel: str) -> None:
    if scheme == ChatScheme.mattermost:
        if not _MATTERMOST_CHANNEL_RE.match(channel):
            raise ValueError("This does not look like a valid Mattermost channel name.")
        return

    if not channel.startswith("#"):
        raise ValueError("Channel names must start with #.")

    if scheme == ChatScheme.irc:
        if not _IRC_CHANNEL_RE.match(channel):
            raise ValueError("This does not look like a valid IRC channel name.")
        return

    if scheme == ChatScheme.matrix:
        localpart = channel.lstrip("#")
        if not localpart or not _MATRIX_LOCALPART_RE.match(localpart):
            raise ValueError("This does not look like a valid Matrix room alias.")
        return

    raise ValueError(f"Unsupported chat protocol: '{scheme}'")


def normalize_chat_channels_text(value: str, *, max_item_len: int = 64) -> str:
    items = _split_list_field(value)

    normalized: list[str] = []
    for item in items:
        compact = str(item).strip().replace(" ", "")
        if not compact:
            continue
        if len(compact) > max_item_len:
            raise ValueError(f"Each value must be at most {max_item_len} characters")

        parsed = urlparse(compact)
        scheme_raw = parsed.scheme.lower()

        if scheme_raw in {"irc", "ircs", "matrix", "mattermost"}:
            scheme = ChatScheme.irc if scheme_raw == "ircs" else ChatScheme(scheme_raw)
            default_server = _get_default_server(scheme) or ""
            default_team = _get_default_team() or ""

            server = _normalize_str(parsed.netloc)
            team = ""

            if scheme == ChatScheme.mattermost:
                path = parsed.path.lstrip("/")
                parts = [p for p in path.split("/") if p]
                channel = ""
                if server == "channels":
                    if len(parts) != 1:
                        raise ValueError(
                            "Mattermost channels must be like mattermost://channels/<channel> or mattermost://server/team/channels/<channel>."
                        )
                    server = default_server
                    channel = parts[0]
                elif len(parts) == 3 and parts[1] == "channels":
                    team = parts[0]
                    channel = parts[2]
                else:
                    raise ValueError(
                        "Mattermost channels must be like mattermost://channels/<channel> or mattermost://server/team/channels/<channel>."
                    )

                channel = channel.strip().lstrip("~")
                _validate_channel_name(scheme=scheme, channel=channel)

                if server and not _SERVER_RE.match(server):
                    raise ValueError("This does not look like a valid Mattermost server name.")

                if server:
                    if not team:
                        if default_server and server == default_server and default_team:
                            team = default_team
                        else:
                            raise ValueError(
                                "Mattermost custom servers require a team name (use ~channel:server:team or mattermost://server/team/channels/channel)."
                            )
                    if not _MATTERMOST_TEAM_RE.match(team):
                        raise ValueError("This does not look like a valid Mattermost team name.")

                if not server or (default_server and server == default_server and team == default_team):
                    normalized.append(f"mattermost://channels/{channel}")
                else:
                    normalized.append(f"mattermost://{server}/{team}/channels/{channel}")
                continue

            # IRC + Matrix
            if server and not _SERVER_RE.match(server):
                raise ValueError("This does not look like a valid server name.")

            if parsed.fragment:
                channel = f"#{parsed.fragment.strip()}"
            else:
                path = parsed.path.lstrip("/").strip()
                channel = path if path.startswith("#") else f"#{path}" if path else ""

            _validate_channel_name(scheme=scheme, channel=channel)

            if not server:
                normalized.append(f"{scheme.value}://{channel}")
            elif default_server and server == default_server:
                normalized.append(f"{scheme.value}://{channel}")
            else:
                normalized.append(f"{scheme.value}://{server}/{channel}")
            continue

        # Plain heuristics:
        if compact.startswith("~"):
            default_server = _get_default_server(ChatScheme.mattermost) or ""
            default_team = _get_default_team() or ""

            cleaned = compact.lstrip("~").strip()
            parts = [p for p in cleaned.split(":") if p]
            channel = parts[0] if parts else ""
            team = ""
            server = ""

            if len(parts) >= 3:
                team = parts[-1]
                server = ":".join(parts[1:-1])
            elif len(parts) == 2:
                server = parts[1]

            channel = channel.strip()
            _validate_channel_name(scheme=ChatScheme.mattermost, channel=channel)

            server = server.strip() or ""
            if server and not _SERVER_RE.match(server):
                raise ValueError("This does not look like a valid Mattermost server name.")

            if server:
                if not team:
                    if default_server and server == default_server and default_team:
                        team = default_team
                    else:
                        raise ValueError(
                            "Mattermost custom servers require a team name (use ~channel:server:team or mattermost://server/team/channels/channel)."
                        )
                if not _MATTERMOST_TEAM_RE.match(team):
                    raise ValueError("This does not look like a valid Mattermost team name.")

            if not server or (default_server and server == default_server and team == default_team):
                normalized.append(f"mattermost://channels/{channel}")
            else:
                normalized.append(f"mattermost://{server}/{team}/channels/{channel}")
            continue

        if compact.startswith("#"):
            default_server = _get_default_server(ChatScheme.irc) or ""
            channel = compact
            server = ""
            if ":" in compact:
                channel, _, server = compact.rpartition(":")
            channel = channel.strip()
            _validate_channel_name(scheme=ChatScheme.irc, channel=channel)

            server = server.strip()
            if server and not _SERVER_RE.match(server):
                raise ValueError("This does not look like a valid IRC server name.")

            if not server or (default_server and server == default_server):
                normalized.append(f"irc://{channel}")
            else:
                normalized.append(f"irc://{server}/{channel}")
            continue

        raise ValueError("This does not look like a valid chat channel.")

    return "\n".join(normalized)


def normalize_chat_nicknames_text(value: str, *, max_item_len: int = 64, allow_irc_channels: bool = False) -> str:
    items = _split_list_field(value)

    normalized: list[str] = []
    for item in items:
        compact = str(item).strip().replace(" ", "")
        if not compact:
            continue
        if len(compact) > max_item_len:
            raise ValueError(f"Each value must be at most {max_item_len} characters")

        parsed = urlparse(compact)
        scheme_raw = parsed.scheme.lower()

        nick = ""
        server = ""
        team = ""

        if scheme_raw in {s.value for s in ChatScheme}:
            scheme = ChatScheme(scheme_raw)
            path = parsed.path.lstrip("/")
            netloc = _normalize_str(parsed.netloc)
            if scheme == ChatScheme.mattermost:
                parts = [p for p in path.split("/") if p]
                if len(parts) >= 2:
                    team = parts[0]
                    if len(parts) >= 3 and parts[1] == "messages" and parts[2].startswith("@"):
                        nick = parts[2].lstrip("@")
                    else:
                        nick = parts[1]
                else:
                    if parts:
                        nick = parts[0]
                    else:
                        # Default stored form: mattermost://<nick>
                        nick = netloc
                        netloc = ""
            else:
                if path:
                    nick = path
                else:
                    # Default stored form: scheme://<nick>
                    nick = netloc
                    netloc = ""
            if not nick and parsed.fragment:
                nick = parsed.fragment.lstrip("#@")
            nick = nick.lstrip("@").strip()
            server = netloc
        else:
            # Heuristics for common inputs:
            # - Matrix: @nick:server
            # - Mattermost: @nick:server:team
            # - IRC legacy: nick or nick:server or nick@server
            if compact.startswith("@") and compact.count(":") >= 2:
                scheme = ChatScheme.mattermost
                value2 = compact.lstrip("@").strip()
                parts = [p for p in value2.split(":") if p]
                nick = parts[0] if parts else ""
                team = parts[-1] if len(parts) >= 2 else ""
                server = ":".join(parts[1:-1]) if len(parts) >= 3 else ""
            elif compact.startswith("@") and ":" in compact:
                scheme = ChatScheme.matrix
                value2 = compact.lstrip("@").strip()
                nick, _, server = value2.rpartition(":")
            else:
                scheme = ChatScheme.irc
                value2 = compact.lstrip("@").strip()
                if ":" in value2:
                    nick, _, server = value2.partition(":")
                elif "@" in value2:
                    nick, _, server = value2.partition("@")
                else:
                    nick, server = value2, ""

        if scheme == ChatScheme.irc:
            if not _IRC_NICK_RE.match(nick) and not (allow_irc_channels and _IRC_CHANNEL_RE.match(nick)):
                if allow_irc_channels:
                    raise ValueError("This does not look like a valid IRC nickname or channel.")
                raise ValueError("This does not look like a valid IRC nickname.")
            if server and not _SERVER_RE.match(server):
                raise ValueError("This does not look like a valid IRC server name.")
        elif scheme == ChatScheme.matrix:
            if not _MATRIX_LOCALPART_RE.match(nick):
                raise ValueError("This does not look like a valid Matrix username.")
            if server and not _SERVER_RE.match(server):
                raise ValueError("This does not look like a valid Matrix server name.")
        elif scheme == ChatScheme.mattermost:
            default_server = _get_default_server(ChatScheme.mattermost) or ""
            default_team = _get_default_team() or ""

            if not _MATTERMOST_USERNAME_RE.match(nick):
                raise ValueError("This does not look like a valid Mattermost username.")
            if server and not _SERVER_RE.match(server):
                raise ValueError("This does not look like a valid Mattermost server name.")

            # If the server is given, we require a team. For the default server we
            # can fill in the default team; for custom servers the team must be explicit.
            if server:
                if not team:
                    if default_server and server == default_server and default_team:
                        team = default_team
                    else:
                        raise ValueError(
                            "Mattermost custom servers require a team name (use @nick:server:team or mattermost://server/team/nick)."
                        )
                if not _MATTERMOST_TEAM_RE.match(team):
                    raise ValueError("This does not look like a valid Mattermost team name.")
        else:
            raise ValueError(f"Unsupported chat protocol: '{scheme}'")

        # Normalize to stored form:
        # - irc/matrix: scheme://nick (no server) or scheme://server/nick
        # - mattermost: mattermost://nick (defaults) or mattermost://server/team/nick
        if scheme == ChatScheme.mattermost:
            if server:
                normalized.append(f"{scheme.value}://{server}/{team}/{nick}")
            else:
                normalized.append(f"{scheme.value}://{nick}")
        else:
            if server:
                normalized.append(f"{scheme.value}://{server}/{nick}")
            else:
                normalized.append(f"{scheme.value}://{nick}")

    return "\n".join(normalized)
