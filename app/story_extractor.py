from yt_dlp.extractor.instagram import InstagramStoryIE


class InstagramStoryMediaIE(InstagramStoryIE):
    """Keep photos in yt-dlp's story playlist alongside video entries.

    The upstream extractor filters out entries without formats, including
    legitimate photos. Extraction runs with process=False, so this photo
    format is never handed to yt-dlp's video downloader.
    """

    def _extract_product_media(self, product_media):
        info = super()._extract_product_media(product_media)
        if product_media.get("media_type") == 1 and info.get("thumbnails"):
            url = info["thumbnails"][-1]["url"]
            info.update(
                url=url, ext="jpg", vcodec="none",
                formats=[{"url": url, "ext": "jpg", "vcodec": "none", "acodec": "none"}],
            )
        return info
