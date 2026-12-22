"""Sending videos out. get(platform, settings) gives the right sender.

What the rest of the app calls:

    get(platform, settings)                 .check() .send(o) .status(id, extra) .cancel(id, extra)
                                            .move(id, extra, when) -> Result, or None = cancel and send again
                                            .disconnect()
    zernio.check_key(key) -> (ok, message)  before saving it as secrets "zernio"
    zernio.Zernio().accounts()              zernio.Zernio().connect_url("instagram")
    zernio.Zernio("tiktok").limits()        what TikTok allows this account (privacy choices and so on)
    zernio.Zernio(...).refresh_media(remote_id, extra, video_path) -> Result     when extra.media_kept is false
    youtube.save_client(client_id, client_secret)
    youtube.begin(redirect_uri) -> url      youtube.finish(query: dict) -> {"ok","name","detail"}
    facebook.list_pages(app_id, app_secret, user_token) -> [{"id","name"}]
    facebook.choose_page(page_id) -> {"ok","name","detail"}
"""

from .base import NAMES, PLATFORMS, Outgoing, Publisher, PublishError, Result

__all__ = ["NAMES", "PLATFORMS", "Outgoing", "PublishError", "Publisher", "Result", "get"]


def get(platform: str, settings: dict | None = None) -> Publisher:
    if platform not in PLATFORMS:
        raise ValueError(f"unknown platform {platform!r}")
    settings = settings or {}
    route = (settings.get("routes") or {}).get(platform, "direct")
    # Instagram and TikTok have no direct way in for a program like this one.
    if platform in ("instagram", "tiktok") or route == "zernio":
        from .zernio import Zernio

        return Zernio(platform, settings)
    if platform == "youtube":
        from .youtube import YouTube

        return YouTube(settings)
    from .facebook import Facebook

    return Facebook(settings)
