"""In-app clip player — Play button on every cut part.

Playback is for checking only; it never blocks or gates the automatic
upload. If QtMultimedia cannot play on this machine, the dialog falls
back to opening the file in the system default player.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget

    MULTIMEDIA_OK = True
except ImportError:  # pragma: no cover - QtMultimedia missing
    MULTIMEDIA_OK = False


class ClipPlayerDialog(QDialog):
    """Plays one cut part (9:16 vertical video) inside the app."""

    def __init__(self, filepath: str, title: str = "", parent=None):
        super().__init__(parent)
        self.filepath = filepath
        self.setWindowTitle(title or Path(filepath).name)
        self.setMinimumSize(420, 620)
        layout = QVBoxLayout(self)
        self.status = QLabel("")
        if MULTIMEDIA_OK:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.player.setAudioOutput(self.audio)
            self.video = QVideoWidget(self)
            self.video.setMinimumSize(380, 540)
            self.player.setVideoOutput(self.video)
            layout.addWidget(self.video)
            btns = QHBoxLayout()
            self.play_btn = QPushButton("▶ Play")
            self.play_btn.clicked.connect(self.toggle)
            pause_btn = QPushButton("⏸ Pause")
            pause_btn.clicked.connect(self.player.pause)
            stop_btn = QPushButton("■ Stop")
            stop_btn.clicked.connect(self.player.stop)
            btns.addWidget(self.play_btn)
            btns.addWidget(pause_btn)
            btns.addWidget(stop_btn)
            layout.addLayout(btns)
            self.player.setSource(QUrl.fromLocalFile(filepath))
            self.player.errorOccurred.connect(
                lambda e, s: self.status.setText(f"Playback error: {s}")
            )
        else:
            self.status.setText(
                "In-app playback is not available on this system.\n"
                "Use the button below to open the clip in your default player."
            )
            open_btn = QPushButton("Open in default player")
            open_btn.clicked.connect(self.open_external)
            layout.addWidget(open_btn)
        layout.addWidget(self.status)

    def toggle(self) -> None:
        if not MULTIMEDIA_OK:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            self.play_btn.setText("▶ Play")
        else:
            self.player.play()
            self.play_btn.setText("⏸ Pause")

    def open_external(self) -> None:
        from PySide6.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl.fromLocalFile(self.filepath))

    def closeEvent(self, event):  # noqa: N802
        if MULTIMEDIA_OK:
            self.player.stop()
        super().closeEvent(event)
