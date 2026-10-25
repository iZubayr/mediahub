class MediaHubError(Exception):
    """Base class for expected, user-facing errors."""


class AudioProcessingBusy(MediaHubError):
    """A bounded audio child was stopped to preserve server headroom."""


class InvalidInstagramUrl(MediaHubError):
    pass


class UnsupportedMedia(MediaHubError):
    pass


class AudioUnavailable(UnsupportedMedia):
    """Metadata resolved, but Instagram exposed no usable audible rendition."""


class MediaNotFound(MediaHubError):
    pass


class PrivateMedia(MediaHubError):
    pass


class AuthenticationRequired(MediaHubError):
    pass


class QueueFull(MediaHubError):
    pass


class UserLimitReached(MediaHubError):
    pass


class MediaTooLarge(MediaHubError):
    pass
