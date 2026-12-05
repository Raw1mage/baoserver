"""Media provider adapters: standalone pure-Python yt-dlp/deno/RSS core and optional ytlite HTTP client."""
from __future__ import annotations

from baoserver.providers.media.playlist_ingest import PlaylistIngestResult, PlaylistIngestor
from baoserver.providers.media.range_proxy import (
    RangeAudioProxy,
    RangeUnsatisfiableError,
    ResolvedStreamUrl,
    ResolvedUrlCache,
    StandaloneAudioStream,
    parse_range,
)
from baoserver.providers.media.rss_channels import (
    ChannelSearchResult,
    ResolvedChannel,
    RssChannelClient,
    parse_atom_feed,
    validate_channel_id,
)
from baoserver.providers.media.standalone import (
    ALLOWED_ENGINE_MODES,
    MediaRouterClient,
    StandaloneMediaClient,
)
from baoserver.providers.media.ytlite import (
    MediaTrack,
    UpstreamAudioStream,
    YtliteClient,
    YtliteError,
)

__all__ = [
    "ALLOWED_ENGINE_MODES",
    "ChannelSearchResult",
    "MediaRouterClient",
    "MediaTrack",
    "PlaylistIngestResult",
    "PlaylistIngestor",
    "RangeAudioProxy",
    "RangeUnsatisfiableError",
    "ResolvedChannel",
    "ResolvedStreamUrl",
    "ResolvedUrlCache",
    "RssChannelClient",
    "StandaloneAudioStream",
    "StandaloneMediaClient",
    "UpstreamAudioStream",
    "YtliteClient",
    "YtliteError",
    "parse_atom_feed",
    "parse_range",
    "validate_channel_id",
]
