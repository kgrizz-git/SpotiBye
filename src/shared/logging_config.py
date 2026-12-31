import logging
import sys


def configure_logging() -> logging.Logger:
    """Configure logging similar to the original monolithic script."""
    # Windowed PyInstaller builds have no stderr. A stream handler would then fail
    # on every record and report the failure to Kivy's stderr wrapper, which logs
    # it again: endless recursion that stops the app from starting.
    handler = logging.StreamHandler() if sys.stderr else logging.NullHandler()
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s - %(levelname)s - %(message)s",
        handlers=[handler],
    )

    logger = logging.getLogger("spotify_playlist_exporter_v2")
    logger.setLevel(logging.DEBUG)

    # Reduce noise from third-party libraries
    logging.getLogger("spotipy").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("requests").setLevel(logging.WARNING)

    return logger


logger = configure_logging()
