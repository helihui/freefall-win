"""主题：深色、霓虹青紫渐变。"""
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPixmap, QPen

ACCENT = QColor("#22d3ee")
ACCENT2 = QColor("#a855f7")
AMBER = QColor("#f59e0b")
RED = QColor("#ef4444")
GREEN = QColor("#22c55e")
BG = QColor(18, 18, 24, 236)
FG = QColor("#f4f4f5")
MUTED = QColor("#a1a1aa")

STATE_COLORS = {
    "listening": (QColor("#22d3ee"), QColor("#3b82f6")),
    "thinking": (QColor("#a855f7"), QColor("#22d3ee")),
    "working": (QColor("#22d3ee"), QColor("#a855f7")),
    "paused": (AMBER, QColor("#fbbf24")),
    "error": (RED, QColor("#f97316")),
    "done": (GREEN, QColor("#22d3ee")),
    "idle": (QColor("#22d3ee"), QColor("#a855f7")),
}

QSS = """
* { font-family: "Segoe UI Variable", "Microsoft YaHei UI", "Segoe UI"; color: #f4f4f5; }
#Panel { background: rgba(18,18,24,244); border: 1px solid rgba(255,255,255,34); border-radius: 18px; }
QLineEdit#Ask { background: rgba(255,255,255,14); border: 1px solid rgba(255,255,255,26); border-radius: 13px;
                padding: 10px 14px; font-size: 14.5px; selection-background-color: #7c3aed; }
QLineEdit#Ask:focus { border: 1px solid #22d3ee; background: rgba(255,255,255,18); }
QPushButton { background: rgba(255,255,255,16); border: 1px solid rgba(255,255,255,26); border-radius: 9px;
              padding: 6px 12px; font-size: 13px; }
QPushButton:hover { background: rgba(255,255,255,30); }
QPushButton#Primary { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #06b6d4, stop:1 #8b5cf6); border: none; font-weight: 600; }
QPushButton#Danger { background: rgba(239,68,68,200); border: none; font-weight: 600; }
QPushButton#Icon { background: transparent; border: none; border-radius: 14px; min-width: 28px; max-width: 28px; min-height: 28px; max-height: 28px; padding: 0px; font-size: 14.5px; color: #d4d4d8; }
QPushButton#Icon:hover { background: rgba(255,255,255,26); color: #ffffff; }
QPushButton#Seg { border-radius: 8px; padding: 5px 0px; font-size: 12px; background: transparent; border: none; color: #a1a1aa; }
QPushButton#Seg:checked { background: rgba(255,255,255,30); color: #ffffff; font-weight: 600; }
#SegBox { background: rgba(255,255,255,10); border-radius: 10px; }
QLabel#Title { font-size: 15px; font-weight: 700; }
QLabel#Muted { color: #a1a1aa; font-size: 12px; }
QLabel#Task { font-size: 14px; font-weight: 600; }
QListWidget { background: transparent; border: none; font-size: 13px; outline: none; }
QListWidget::item { padding: 4px 2px; border-radius: 6px; }
QListWidget::item:selected { background: rgba(255,255,255,18); }
QScrollBar:vertical { background: transparent; width: 8px; }
QScrollBar::handle:vertical { background: rgba(255,255,255,40); border-radius: 4px; min-height: 20px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QDialog, QTabWidget::pane, QWidget#SettingsPage { background: #16161d; }
QTabBar::tab { background: transparent; padding: 8px 14px; color: #a1a1aa; }
QTabBar::tab:selected { color: #ffffff; border-bottom: 2px solid #22d3ee; }
QComboBox, QLineEdit, QSpinBox { background: rgba(255,255,255,14); border: 1px solid rgba(255,255,255,30);
              border-radius: 7px; padding: 5px 8px; min-height: 20px; }
QComboBox QAbstractItemView { background: #1f1f28; selection-background-color: #7c3aed; }
QCheckBox { spacing: 8px; }
QToolTip { background: #1f1f28; color: #f4f4f5; border: 1px solid #333; }
QMenu { background: #1b1b24; border: 1px solid rgba(255,255,255,32); border-radius: 10px; padding: 6px; }
QMenu::item { padding: 6px 14px; border-radius: 6px; font-size: 12.5px; color: #e4e4e7; }
QMenu::item:selected { background: rgba(56,189,248,45); color: #ffffff; }
QMenu::separator { height: 1px; background: rgba(255,255,255,18); margin: 4px 8px; }
"""


def pointer_path(size: float) -> QPainterPath:
    """伴随光标的形状：圆润的箭头。尖端在 (0,0)。"""
    s = size
    p = QPainterPath()
    p.moveTo(0, 0)
    p.lineTo(s * 0.92, s * 0.38)
    p.quadTo(s * 0.52, s * 0.50, s * 0.40, s * 0.92)
    p.closeSubpath()
    return p


def eye_icon(size: int = 32) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor("#a1a1aa"), size / 14))
    path = QPainterPath()
    path.moveTo(size * 0.1, size * 0.5)
    path.quadTo(size * 0.5, size * 0.12, size * 0.9, size * 0.5)
    path.quadTo(size * 0.5, size * 0.88, size * 0.1, size * 0.5)
    p.drawPath(path)
    p.setBrush(QColor("#a1a1aa"))
    p.drawEllipse(QPointF(size * 0.5, size * 0.5), size * 0.12, size * 0.12)
    p.end()
    return QIcon(pm)


def app_icon(size: int = 64) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(QPointF(0, 0), QPointF(size, size))
    g.setColorAt(0, ACCENT)
    g.setColorAt(1, ACCENT2)
    p.translate(size * 0.14, size * 0.10)
    path = pointer_path(size * 0.80)
    p.setPen(QPen(QColor(255, 255, 255, 230), size / 22))
    p.setBrush(g)
    p.drawPath(path)
    p.end()
    return QIcon(pm)
