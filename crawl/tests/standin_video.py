# LIFESPAN: permanent
"""A yt-dlp extractor for the local stand-in's /video/<id> pages, so the real yt-dlp (options, subtitle selection, file writing)
runs in the tests without a network. Loaded through CRAWL_VIDEO_EXTRA_EXTRACTORS=tests.standin_video.StandInIE."""
from yt_dlp.extractor.common import InfoExtractor

from .standin_services import video_info


class StandInIE(InfoExtractor):
    IE_NAME = "standin"
    _VALID_URL = r"https?://(?P<host>127\.0\.0\.1:\d+)/video/(?P<id>\w+)$"

    def _real_extract(self, url):
        host, video_id = self._match_valid_url(url).group("host", "id")
        return video_info(host, video_id)
