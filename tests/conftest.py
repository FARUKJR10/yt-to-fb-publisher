"""pytest configuration for YT to FB Publisher-Faruk v1."""

import os
import sys
from pathlib import Path

# Offscreen Qt (no display on this VM). Must be set before Qt is imported.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Qt WebEngine cannot initialise on this VM without these: no sandbox
# and no GPU here. Must be set before QtWebEngine initialises, i.e.
# before any Qt import that touches WebEngine — so set them here, at
# collection time. (On the owner's real laptop these are not needed.)
os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS", "--no-sandbox --disable-gpu"
)

# WebEngine's GL bits (libEGL etc.) live in the workspace's extracted
# system libs on this VM. dlopen() consults LD_LIBRARY_PATH at call
# time, so prepending them here — before Qt is imported — works.
# Only prepend directories that actually exist.
_QT_LIBS = Path.home() / "workspace" / ".qt-libs"
for _sub in ("egl/usr/lib/x86_64-linux-gnu", "libxtst/usr/lib/x86_64-linux-gnu"):
    _d = _QT_LIBS / _sub
    if _d.is_dir():
        _old = os.environ.get("LD_LIBRARY_PATH", "")
        if str(_d) not in _old.split(":"):
            os.environ["LD_LIBRARY_PATH"] = str(_d) + (":" + _old if _old else "")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    """A single QApplication for all Qt tests in the session."""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication(["-test"])
    yield app
    # Explicit teardown: destroy every top-level widget BEFORE the
    # QApplication goes away. Qt WebEngine objects (view/page/profile)
    # outliving the QApplication segfault at exit, so flush all
    # pending deleteLater() calls here, then quit.
    for widget in list(app.topLevelWidgets()):
        try:
            widget.close()
        except Exception:
            pass
        widget.deleteLater()
    app.processEvents()
    app.quit()
    app.processEvents()


@pytest.fixture()
def tmp_state(tmp_path):
    """A StateStore pointed at a temp dir (never touches ~/.config)."""
    from state import StateStore

    return StateStore(tmp_path / "state.json")
