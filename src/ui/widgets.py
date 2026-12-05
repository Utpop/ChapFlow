# -*- coding: utf-8 -*-
"""通用组件：卡片、统计行、封面、日志、点阵背景、空状态、目录项代理"""

from __future__ import annotations

from PySide6.QtCore import (QModelIndex, QPoint, QRect, QSize, QStringListModel,
                            Qt, QTimer, Signal)
from PySide6.QtGui import (QAction, QColor, QFont, QKeySequence, QPainter, QPen,
                           QPixmap, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox,
                               QCompleter, QFrame, QHBoxLayout, QInputDialog,
                               QMessageBox, QLabel, QLayout, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QRadioButton,
                               QSizePolicy, QSpinBox, QStyle, QStyledItemDelegate,
                               QToolButton, QTreeView, QVBoxLayout, QWidget)

from . import icons, splitmem
from .models import COUNT_ROLE
from .tokens import COLORS, FONTS, METRICS


class ElideLabel(QLabel):
    """单行文本：按可用宽度省略，完整内容放 tooltip"""

    def __init__(self, text: str = "", parent=None):
        super().__init__("", parent)
        self._full = text
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text
        self.setToolTip(text)
        self._apply()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply()

    def showEvent(self, event):
        super().showEvent(event)
        self._apply()

    def _apply(self) -> None:
        # 尚未完成布局时保留原文，避免被省略成空串
        if self.width() <= 8:
            return
        fm = self.fontMetrics()
        super().setText(fm.elidedText(self._full, Qt.ElideRight, max(0, self.width() - 2)))


class Card(QFrame):
    """白底、轻边框、11px 圆角的卡片（规范 §4.4）"""

    def __init__(self, title: str = "", parent=None):
        super().__init__(parent)
        self.setProperty("card", True)
        self._layout = QVBoxLayout(self)
        pad = METRICS["card_pad"]
        self._layout.setContentsMargins(pad, 15, pad, pad)
        self._layout.setSpacing(10)
        self.header = None
        self.title_label = None
        if title:
            self.header = QWidget(self)
            hl = QHBoxLayout(self.header)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(8)
            self.header.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            self.title_label = QLabel(title, self.header)
            self.title_label.setObjectName("CardTitle")
            hl.addWidget(self.title_label)
            hl.addStretch(1)
            self._header_layout = hl
            self._layout.addWidget(self.header)

    def add_header_widget(self, w: QWidget) -> None:
        if self.header is not None:
            self._header_layout.addWidget(w)

    def body(self) -> QVBoxLayout:
        return self._layout

    def add_stretch(self, factor: int = 1) -> None:
        self._layout.addStretch(factor)

    def add(self, w) -> None:
        self._layout.addWidget(w)


class StatRow(QWidget):
    """左标签右数值的统计行"""

    def __init__(self, label: str, value: str = "—", parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self._label = QLabel(label)
        self._label.setObjectName("FieldLabel")
        self._value = QLabel(value)
        self._value.setObjectName("StatValue")
        self._value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lay.addWidget(self._label)
        lay.addStretch(1)
        lay.addWidget(self._value)

    def set_value(self, value: str, warn: bool = False) -> None:
        self._value.setText(value)
        self._value.setObjectName("StatValueWarn" if warn else "StatValue")
        self._value.style().unpolish(self._value)
        self._value.style().polish(self._value)

    def set_label(self, text: str) -> None:
        self._label.setText(text)


class CoverView(QWidget):
    """封面缩略图；无封面/加载失败时画统一占位"""

    W, H = 72, 96

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(self.W, self.H)
        self._pm: QPixmap | None = None

    def set_image(self, data: bytes | None) -> None:
        if not data:
            self._pm = None
        else:
            pm = QPixmap()
            if pm.loadFromData(data):
                w, h = max(1, self.width()), max(1, self.height())
                self._pm = pm.scaled(w, h, Qt.KeepAspectRatioByExpanding,
                                     Qt.SmoothTransformation)
            else:
                self._pm = None
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        path_r = 8
        if self._pm is not None:
            p.save()
            clip = p.clipPath  # 保持接口一致
            p.setClipRect(rect)
            scaled = self._pm
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            p.drawPixmap(x, y, scaled)
            p.restore()
        else:
            p.setPen(QPen(QColor(COLORS["border"]), 1))
            p.setBrush(QColor(COLORS["surface_subtle"]))
            p.drawRoundedRect(rect, path_r, path_r)
            icon = icons.icon("book", COLORS["disabled"], 30)
            icon.paint(p, QRect(0, self.H // 2 - 22, self.W, 30), Qt.AlignCenter)
            p.setPen(QColor(COLORS["disabled"]))
            f = QFont(FONTS["family"], 7)
            p.setFont(f)
            p.drawText(QRect(0, self.H // 2 + 10, self.W, 18), Qt.AlignCenter, "无封面")
        p.setPen(QPen(QColor(COLORS["border"]), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(rect, path_r, path_r)
        p.end()


class ChapterTree(QTreeView):
    """目录树：点击空白区域清除选择（这样"新建大标题"按钮可以走新建空组的路径）"""

    def mousePressEvent(self, event):
        if not self.indexAt(event.position().toPoint()).isValid():
            self.clearSelection()
            self.setCurrentIndex(QModelIndex())
        super().mousePressEvent(event)


LOG_ROLE = Qt.UserRole + 10
LOG_ACTION_ROLE = Qt.UserRole + 11
LOG_DETAIL_ROLE = Qt.UserRole + 12
LOG_LEVEL_ROLE = Qt.UserRole + 13
LOG_COLOR = {"info": COLORS["text_secondary"], "ok": COLORS["accent"],
             "warn": COLORS["warning"], "error": COLORS["danger"]}


class LogDelegate(QStyledItemDelegate):
    """时间 / 动作 / 描述 三列式绘制，描述过长自动省略（规范 §12：不为每条创建控件）"""

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = option.rect.adjusted(6, 0, -6, 0)
        fm = painter.fontMetrics()
        if option.state & QStyle.State_MouseOver:
            painter.fillRect(rect, QColor("#F3F5F6"))

        time_text = index.data(LOG_ROLE) or ""
        action = index.data(LOG_ACTION_ROLE) or ""
        detail = index.data(LOG_DETAIL_ROLE) or ""
        level = index.data(LOG_LEVEL_ROLE) or "info"

        x = rect.left() + 2
        ty = rect.top() + (rect.height() - fm.height()) // 2
        painter.setPen(QColor(COLORS["text_secondary"]))
        painter.drawText(QRect(x, ty, 44, fm.height()), Qt.AlignLeft | Qt.AlignVCenter, time_text)
        x += 48
        painter.setPen(QColor(LOG_COLOR.get(level, COLORS["text_secondary"])))
        painter.drawText(QRect(x, ty, 52, fm.height()), Qt.AlignLeft | Qt.AlignVCenter, action)
        x += 56
        painter.setPen(QColor(COLORS["text_primary"]))
        width = max(10, rect.right() - x - 2)
        painter.drawText(QRect(x, ty, width, fm.height()),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         fm.elidedText(detail, Qt.ElideRight, width))
        painter.restore()

    def sizeHint(self, option, index):
        return QSize(120, 26)


class LogView(QListWidget):
    """操作日志：只存数据，绘制交给委托"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setSelectionMode(QListWidget.NoSelection)
        self.setFocusPolicy(Qt.NoFocus)
        self.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setItemDelegate(LogDelegate(self))
        self.setStyleSheet("QListWidget { background: transparent; border: none; padding: 0; }")

    def add_entry(self, time_text: str, action: str, detail: str, level: str = "info") -> None:
        item = QListWidgetItem()
        item.setData(LOG_ROLE, time_text)
        item.setData(LOG_ACTION_ROLE, action)
        item.setData(LOG_DETAIL_ROLE, detail)
        item.setData(LOG_LEVEL_ROLE, level)
        item.setToolTip("%s  %s  %s" % (time_text, action, detail))
        item.setSizeHint(QSize(120, 26))
        self.insertItem(0, item)

    def clear_log(self) -> None:
        self.clear()


class DottedBackground(QWidget):
    """低对比点阵纹理（规范 §4.5，可关闭）"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.enabled = True

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(COLORS["window_bg"]))
        if not self.enabled:
            p.end()
            return
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(32, 36, 40, 12))
        step = 18
        for y in range(0, self.height(), step):
            for x in range(0, self.width(), step):
                p.drawEllipse(x, y, 1.6, 1.6)
        p.end()


class EmptyState(QWidget):
    """空状态：图标 + 标题 + 说明（不显示伪造数据）"""

    def __init__(self, icon_name: str = "doc", title: str = "", hint: str = "", parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(8)
        lay.addStretch(1)
        ic = QLabel()
        ic.setPixmap(icons.icon(icon_name, COLORS["disabled"], 34).pixmap(34, 34))
        ic.setAlignment(Qt.AlignCenter)
        self._title = QLabel(title)
        self._title.setAlignment(Qt.AlignCenter)
        self._title.setStyleSheet("color:%s; font-weight:600;" % COLORS["text_secondary"])
        self._hint = QLabel(hint)
        self._hint.setObjectName("Muted")
        self._hint.setAlignment(Qt.AlignCenter)
        self._hint.setWordWrap(True)
        lay.addWidget(ic)
        lay.addWidget(self._title)
        lay.addWidget(self._hint)
        lay.addStretch(1)

    def set_text(self, title: str, hint: str = "") -> None:
        self._title.setText(title)
        self._hint.setText(hint)


class ChapterDelegate(QStyledItemDelegate):
    """目录项绘制：选中浅绿底 + 深绿字、悬停浅灰、分组显示子项数量"""

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        selected = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        rect = option.rect.adjusted(0, 1, -2, -1)

        if selected:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(COLORS["accent_soft"]))
            painter.drawRoundedRect(rect, 6, 6)
        elif hover:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#E3E8EA"))
            painter.drawRoundedRect(rect, 6, 6)

        icon = index.data(Qt.DecorationRole)
        icon_size = 16
        ix = rect.left() + 4
        iy = rect.center().y() - icon_size // 2 + 1
        if icon is not None:
            icon.paint(painter, QRect(ix, iy, icon_size, icon_size))

        count = index.data(COUNT_ROLE) or 0
        right_pad = 40 if count > 0 else 8

        text_rect = QRect(ix + icon_size + 7, rect.top(),
                          max(10, rect.right() - (ix + icon_size + 7) - right_pad),
                          rect.height())
        painter.setFont(option.font)
        painter.setPen(QColor(COLORS["accent_hover"] if selected else COLORS["text_primary"]))
        fm = painter.fontMetrics()
        title = index.data(Qt.DisplayRole) or ""
        painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter,
                         fm.elidedText(title, Qt.ElideRight, text_rect.width()))

        if count > 0:
            label = str(count)
            w = 10 + len(label) * 6
            badge = QRect(rect.right() - w - 6, rect.center().y() - 9, w, 18)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(COLORS["surface"] if selected else COLORS["surface_subtle"]))
            painter.drawRoundedRect(badge, 9, 9)
            painter.setPen(QColor(COLORS["text_secondary"]))
            f = painter.font()
            f.setPointSizeF(max(7.0, f.pointSizeF() - 1.0))
            painter.setFont(f)
            painter.drawText(badge, Qt.AlignCenter, label)
        painter.restore()

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)
        return QSize(s.width(), METRICS["tree_row"])


class PlanRowDelegate(QStyledItemDelegate):
    """重新编号预览行：序号 | 旧名 → 新名 | 「补」徽标

    以前每行用 QWidget + QLabel 拼，几千章就是上万控件，切个选项卡好几秒；
    改为整表委托绘制、只画可见行。列宽只与行宽有关（与行内容无关），
    「补」徽标不会把箭头/右列的竖线挤歪：
        左右边距 8、列间距 10、序号列 26、箭头列 20、徽标列 34，
        旧名/新名两列均分剩余宽度。
    行数据存 item 的 Qt.UserRole 字典：
        普通行 {"num": int, "old": str, "new": str, "added": bool}
        分组头 {"sep": str}
    """

    ROW_H = 30
    MARGIN = 8
    GAP = 10
    IDX_W = 26
    ARROW_W = 20
    TAG_W = 34

    def __init__(self, parent=None):
        super().__init__(parent)
        self._arrow = icons.icon("chevron-right", COLORS["text_secondary"],
                                 14).pixmap(14, 14)

    def columns(self, width: int):
        """各列左缘 x —— 只依赖行宽，任意行一致（箭头/右列竖线永远对齐）"""
        flex = max(10, (width - self.MARGIN * 2 - self.IDX_W - self.ARROW_W
                        - self.TAG_W - self.GAP * 4) // 2)
        idx_x = self.MARGIN
        old_x = idx_x + self.IDX_W + self.GAP
        arrow_x = old_x + flex + self.GAP
        new_x = arrow_x + self.ARROW_W + self.GAP
        tag_x = new_x + flex + self.GAP
        return idx_x, old_x, arrow_x, new_x, tag_x

    def sizeHint(self, option, index):
        return QSize(120, self.ROW_H)

    def paint(self, painter, option, index):
        data = index.data(Qt.UserRole)
        if not isinstance(data, dict):
            data = {}
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = option.rect.adjusted(0, 1, -2, -1)

        if option.state & QStyle.State_Selected:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(COLORS["accent_soft"]))
            painter.drawRoundedRect(rect, 6, 6)
        elif option.state & QStyle.State_MouseOver:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#E3E8EA"))
            painter.drawRoundedRect(rect, 6, 6)

        # 分组头：一行粗体标题
        if data.get("sep"):
            f = QFont(option.font)
            f.setBold(True)
            f.setPointSizeF(max(9.0, f.pointSizeF()))
            painter.setFont(f)
            painter.setPen(QColor(COLORS["text_primary"]))
            painter.drawText(rect.adjusted(self.MARGIN, 0, -self.MARGIN, 0),
                             Qt.AlignLeft | Qt.AlignVCenter, str(data["sep"]))
            painter.restore()
            return

        idx_x, old_x, arrow_x, new_x, tag_x = self.columns(rect.width())
        old_w = arrow_x - self.GAP - old_x
        new_w = tag_x - self.GAP - new_x
        cy = rect.center().y()
        fm = painter.fontMetrics()

        # 序号（灰，固定宽）
        painter.setFont(option.font)
        painter.setPen(QColor(COLORS["text_secondary"]))
        painter.drawText(QRect(idx_x, rect.top(), self.IDX_W, rect.height()),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         "%02d" % (data.get("num") or 0))
        # 旧名（灰，超宽省略）
        painter.drawText(QRect(old_x, rect.top(), old_w, rect.height()),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         fm.elidedText(str(data.get("old", "")), Qt.ElideRight, old_w))
        # 箭头（14px 图标在 20px 列里居中）
        painter.drawPixmap(arrow_x + (self.ARROW_W - 14) // 2, cy - 7, self._arrow)
        # 新名（深色加粗，超宽省略）
        f = QFont(option.font)
        f.setBold(True)
        painter.setFont(f)
        painter.setPen(QColor(COLORS["text_primary"]))
        painter.drawText(QRect(new_x, rect.top(), new_w, rect.height()),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         fm.elidedText(str(data.get("new", "")), Qt.ElideRight, new_w))
        # 「补」徽标（Badge 胶囊；未补号的行什么都不画，列宽照样保留）
        if data.get("added"):
            label = "补"
            fw = painter.fontMetrics().horizontalAdvance(label)
            bw = fw + 16
            badge = QRect(tag_x + (self.TAG_W - bw) // 2, cy - 9, bw, 18)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(COLORS["accent_soft"]))
            painter.drawRoundedRect(badge, 9, 9)
            painter.setPen(QColor(COLORS["accent_hover"]))
            painter.drawText(badge, Qt.AlignCenter, label)
        painter.restore()


class StatusDot(QLabel):
    """10px 状态灯：level 属性 ok(绿) / warn(黄) / error(红) / off(灰)，颜色由 QSS 控制"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("StatusDot")
        self.setFixedSize(10, 10)
        self._level = "off"
        self.setLevel("off")

    def setLevel(self, level: str) -> None:
        if self._level == level:
            return
        self._level = level
        self.setProperty("level", level)
        self.style().unpolish(self)
        self.style().polish(self)

    def level(self) -> str:
        return self._level


class FlowLayout(QLayout):
    """流式布局：一行放不下就换行（窄窗口 / 小屏自适应用）"""

    def __init__(self, parent=None, margin: int = 0, h_spacing: int = 8,
                 v_spacing: int = 8):
        super().__init__(parent)
        self._items = []
        self._h = h_spacing
        self._v = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):            # noqa: N802 - Qt 接口
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):                # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):                # noqa: N802
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):      # noqa: N802
        return Qt.Orientations(0)

    def hasHeightForWidth(self):        # noqa: N802
        return True

    def heightForWidth(self, width):    # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):        # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def _widest_and_tallest(self):
        """所有条目里最宽的一个 + 最高的一个（各自取最大值，不混在一起）。

        以前写成 size.expandedTo(item.sizeHint())，语义是「取所有条目的宽高最大值」，
        看起来对，但 QSize() 起点是 (-1,-1)，且 expandedTo 会同时扩宽和高 ——
        结果只要有一个条目报出很大的高度，整个布局的 sizeHint 就被抬高，
        父级按这个高度预留空间，实际只需要一行。单选标签那行因此虚报了 3 倍高度。
        """
        widest = tallest = 0
        for item in self._items:
            hint = item.sizeHint()
            widest = max(widest, hint.width())
            tallest = max(tallest, hint.height())
        return widest, tallest

    def sizeHint(self):                 # noqa: N802
        widest, tallest = self._widest_and_tallest()
        m = self.contentsMargins()
        return QSize(widest + m.left() + m.right(),
                     tallest + m.top() + m.bottom())

    def minimumSize(self):              # noqa: N802
        # 最小尺寸只保证「至少放下一个条目」：允许换行，
        # 所以宽度可以比最宽的条目小，高度交给 heightForWidth 算。
        widest, tallest = self._widest_and_tallest()
        m = self.contentsMargins()
        return QSize(min(widest, 120) + m.left() + m.right(),
                     tallest + m.top() + m.bottom())

    def _do_layout(self, rect, test_only: bool) -> int:
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = area.x(), area.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            if line_h and x + hint.width() > area.right() + 1:   # 放不下就换行
                x = area.x()
                y += line_h + self._v
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._h
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


class ChoiceChips(QWidget):
    """分段控件：一条轨道包住所有选项，选中的那块浮起为白底。

    为什么不用 QRadioButton：单选圈的可点区域只有文字那么宽，三个选项横排时
    眼睛要来回找那个小圆点。
    为什么也不用「实心强调色药丸」：三个选项各自是一块深绿时会同时出现三团
    高饱和色块，比卡片标题更抢眼，把层级搞反了。分段控件的轨道是一整块，
    选中项靠「浮起」（白底 + 细边框）区分，强调色留给页面主操作。

    窄窗口下自动换行，轨道会变成两行 —— 所以仍走 FlowLayout。
    """

    changed = Signal(str)

    def __init__(self, options, value=None, parent=None, tip: str = "",
                 vertical: bool = False):
        super().__init__(parent)
        self._buttons: dict = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._vertical = bool(vertical)

        # 轨道直接由本控件自己画（paintEvent），不再套一层 QFrame：
        # QFrame 的 sizeHint 来自内层 FlowLayout 的「单个条目最宽值」，
        # 不是「所有条目之和」，套一层会让轨道被算窄，三个选项被迫换成两行。
        self.setObjectName("SegTrack")
        self._pad = 3
        if self._vertical:      # 一列排布：每个选项各占一行
            flow = QVBoxLayout(self)
            flow.setContentsMargins(self._pad, self._pad, self._pad, self._pad)
            flow.setSpacing(3)
            flow.setAlignment(Qt.AlignLeft)
        else:
            flow = FlowLayout(self, self._pad, 3, 3)
        for label, val in options:
            b = QPushButton(label)
            b.setObjectName("SegItem")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _checked=False, v=val: self._pick(v))
            self._group.addButton(b)
            self._buttons[val] = b
            if self._vertical:
                b.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
                flow.addWidget(b, 0, Qt.AlignLeft)     # 纵向：一行一个，左对齐
            else:
                flow.addWidget(b)                      # 横向：流式换行
        if tip:
            self.setToolTip(tip)
        # 让父布局按“当前宽度下的高度”来分配：窄的时候才会真的换行。
        # 横向用 Maximum：轨道只包住选项，不要被拉到整行宽 ——
        # 拉满之后右侧会留一大片空白，看起来像「这里本来还有内容」。
        policy = QSizePolicy(QSizePolicy.Maximum, QSizePolicy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        first = value if value in self._buttons else next(iter(self._buttons), None)
        if first is not None:
            self.setValue(first)

    # -- 取值 ------------------------------------------------------------
    def value(self):
        return next((v for v, b in self._buttons.items() if b.isChecked()), None)

    def setValue(self, value) -> None:
        if value in self._buttons:
            self._buttons[value].setChecked(True)

    def labels(self):
        return [b.text() for b in self._buttons.values()]

    def sizeHint(self):                 # noqa: N802 - Qt 接口
        # 一行选项的高度（含轨道上下内边距）；宽度取「所有选项排成一行」的总宽 +
        # 轨道左右内边距，这样父级知道地方够就一行放完，窄了才自动换成两行。
        if self._vertical:
            return super().sizeHint()
        widest = tallest = 0
        for b in self._buttons.values():
            hint = b.sizeHint()
            widest += hint.width() + 3
            tallest = max(tallest, hint.height())
        pad = self._pad * 2
        return QSize(max(0, widest - 3) + pad, tallest + pad)

    def paintEvent(self, event):        # noqa: N802 - Qt 接口
        """画出分段控件的轨道：圆角浅灰底 + 一圈细边框。"""
        from PySide6.QtGui import QPainter, QPen
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        radius = self.property("trackRadius") or 7
        painter.setPen(QPen(QColor(COLORS["border"]), 1))
        painter.setBrush(QColor(COLORS["surface_subtle"]))
        painter.drawRoundedRect(rect, radius, radius)

    def _pick(self, value) -> None:
        self.setValue(value)
        self.changed.emit(value)


class CountBlock(QFrame):
    """大色块统计：实心圆图标 + 大号数字 + 说明，整块上色（绿=通过 / 黄=警告 / 红=错误）"""

    def __init__(self, icon_name: str, value: int, label: str, tone: str = "ok",
                 parent=None):
        super().__init__(parent)
        self.setObjectName("CountBlock")
        self.setProperty("tone", tone)
        self.setFixedHeight(70)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        h = QHBoxLayout(self)
        h.setContentsMargins(16, 12, 16, 12)
        h.setSpacing(12)

        disc = QLabel()
        disc.setObjectName("CountDisc")
        disc.setProperty("tone", tone)
        disc.setFixedSize(30, 30)
        disc.setAlignment(Qt.AlignCenter)
        disc.setPixmap(icons.icon(icon_name, "#FFFFFF", 17).pixmap(17, 17))
        h.addWidget(disc, 0, Qt.AlignVCenter)

        col = QVBoxLayout()
        col.setSpacing(0)
        self.value_label = QLabel(str(value))
        self.value_label.setObjectName("CountValue")
        self.text_label = QLabel(label)
        self.text_label.setObjectName("CountLabel")
        col.addWidget(self.value_label)
        col.addWidget(self.text_label)
        h.addLayout(col, 1)


PREVIEW_TITLE_ROLE = Qt.UserRole + 1
PREVIEW_META_ROLE = Qt.UserRole + 2


class ChapterPreviewDelegate(QStyledItemDelegate):
    """章节预览行：序号 | 标题 | 备注（章节字数）

    与 PlanRowDelegate 同样只画可见行：几千章也不建任何子控件。
    列宽只与行宽有关，所以每行的序号列与备注列都严格对齐。
    """

    ROW_H = 28
    MARGIN = 8
    GAP = 10
    IDX_W = 26
    META_MIN = 40

    def sizeHint(self, option, index):
        return QSize(120, self.ROW_H)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = option.rect.adjusted(0, 1, -2, -1)

        if option.state & QStyle.State_Selected:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(COLORS["accent_soft"]))
            painter.drawRoundedRect(rect, 6, 6)
        elif option.state & QStyle.State_MouseOver:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#E3E8EA"))
            painter.drawRoundedRect(rect, 6, 6)

        title = str(index.data(PREVIEW_TITLE_ROLE) or "")
        meta = str(index.data(PREVIEW_META_ROLE) or "")
        idx = index.data(Qt.UserRole)
        idx = idx if isinstance(idx, int) else -1

        fm = painter.fontMetrics()
        meta_w = min(120, fm.horizontalAdvance(meta) + 8) if meta else 0
        left = rect.left() + self.MARGIN
        idx_rect = QRect(left, rect.top(), self.IDX_W, rect.height())
        title_x = left + self.IDX_W + self.GAP
        title_w = max(10, rect.right() - self.MARGIN - meta_w - self.GAP - title_x)

        painter.setFont(option.font)
        painter.setPen(QColor(COLORS["text_secondary"]))
        painter.drawText(idx_rect, Qt.AlignLeft | Qt.AlignVCenter,
                         "%02d" % (idx + 1) if idx >= 0 else "")
        painter.setPen(QColor(COLORS["text_primary"]))
        painter.drawText(QRect(title_x, rect.top(), title_w, rect.height()),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         fm.elidedText(title, Qt.ElideRight, title_w))
        if meta:
            painter.setPen(QColor(COLORS["text_secondary"]))
            painter.drawText(QRect(rect.right() - self.MARGIN - meta_w, rect.top(),
                                   meta_w, rect.height()),
                             Qt.AlignRight | Qt.AlignVCenter, meta)
        painter.restore()


class ChapterPreviewList(QListWidget):
    """章节预览列表：可多选删除识别错的章节。

    删除只作用于“本次生成”（引擎按索引跳过），不动原文件；
    重新切分（改分章规则 / 标题级别 / 换文件）时删除记录会自动清空。
    """

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._titles: list = []
        self._deleted: set = set()      # 用户手动删除
        self._auto: set = set()         # 按「跳过疑似混入正文的标题」自动跳过
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.setToolTip("按住 Ctrl / Shift 可多选，按 Delete 删除识别有误的章节；仅影响本次生成")
        self.setItemDelegate(ChapterPreviewDelegate(self))
        self._del_shortcut = QShortcut(QKeySequence.Delete, self)
        self._del_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self._del_shortcut.activated.connect(self.delete_selected)

    # -- 数据 ------------------------------------------------------------
    def set_chapters(self, chapters) -> None:
        """chapters: [(标题, 备注), …]；重新切分时清空之前的删除记录"""
        self._titles = [(str(t), str(m or "")) for t, m in chapters]
        self._deleted.clear()
        self._auto.clear()
        self._rebuild()

    def all_chapters(self) -> list:
        """完整切分结果 [(标题, 备注), …]（未被删除时的原始顺序）"""
        return list(self._titles)

    def set_auto_skip(self, indices) -> None:
        """按规则自动跳过若干章（0 基序号）；与手动删除互不影响，可整体取消"""
        new = {int(i) for i in indices}
        if new == self._auto:
            return
        self._auto = new
        self._rebuild()
        self.changed.emit()

    def auto_count(self) -> int:
        return len(self._auto - self._deleted)

    def skipped(self) -> set:
        return self._deleted | self._auto

    def deleted_indices(self) -> list:
        return sorted(self.skipped())

    def deleted_count(self) -> int:
        return len(self.skipped())

    def remaining_count(self) -> int:
        return len(self._titles) - len(self.skipped())

    # -- 交互 ------------------------------------------------------------
    def delete_selected(self) -> None:
        rows = sorted({i.row() for i in self.selectedIndexes()}, reverse=True)
        if not rows:
            return
        for row in rows:
            item = self.item(row)
            if item is None:
                continue
            self._deleted.add(int(item.data(Qt.UserRole)))
        self._rebuild()
        self.changed.emit()

    def restore_all(self) -> None:
        """恢复全部被删/被跳过的章节"""
        if not self._deleted and not self._auto:
            return
        self._deleted.clear()
        self._auto.clear()
        self._rebuild()
        self.changed.emit()

    def _menu(self, pos) -> None:
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        act_del = QAction("删除选中章节", self)
        act_del.setShortcut(QKeySequence.Delete)
        act_del.setEnabled(bool(self.selectedIndexes()))
        act_del.triggered.connect(self.delete_selected)
        act_restore = QAction("恢复全部章节", self)
        act_restore.setEnabled(bool(self._deleted or self._auto))
        act_restore.triggered.connect(self.restore_all)
        menu.addAction(act_del)
        menu.addAction(act_restore)
        menu.exec(self.viewport().mapToGlobal(pos))

    # -- 渲染 ------------------------------------------------------------
    def _rebuild(self) -> None:
        """整表重建：只存数据，绘制交给委托。

        以前每章建 QWidget + QHBoxLayout + 2~3 个 QLabel：2000 章要 698 ms，
        且每次删除/恢复都全量重建。改成 item 只带数据 + 委托画可见行，
        与 NumberingDialog 的 PlanRowDelegate 同一套策略。
        """
        self.clear()
        skipped = self.skipped()
        for idx, (title, meta) in enumerate(self._titles):
            if idx in skipped:
                continue
            item = QListWidgetItem()
            item.setData(Qt.UserRole, idx)          # 记住它在整份切分里的原始序号
            item.setData(PREVIEW_TITLE_ROLE, title)
            item.setData(PREVIEW_META_ROLE, meta)
            item.setToolTip(title)
            item.setSizeHint(QSize(120, ChapterPreviewDelegate.ROW_H))
            # 必须逐条 addItem：QListWidget.addItems() 的签名是「字符串列表」，
            # 传 QListWidgetItem 列表时 PySide6 只做一次失败的转换（控制台打
            # "Cannot copy-convert … to C++"），结果是行数对、data 全为 None，
            # 删除时 int(None) 直接 TypeError。
            self.addItem(item)


class _WrapLabel(QLabel):
    """自动换行的说明文字，高度按真实宽度精确计算。

    QLabel 设了 setWordWrap(True) 之后，sizeHint 仍按「文字自然宽度」估算行数：
    宽度还没定下来时（构造阶段 width=0）它会把一句话算成两三行，报出 56px，
    而实际渲染只要 24px。父布局按这个值预留空间，多出来的高度就变成说明文字
    下方的一块空白。

    这里用 QTextDocument 精确排版取真实高度，并让布局走 heightForWidth。
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setWordWrap(True)
        policy = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hasHeightForWidth(self) -> bool:      # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:   # noqa: N802
        if width <= 0:
            return self.fontMetrics().height()
        from PySide6.QtGui import QTextDocument
        doc = QTextDocument(self)
        doc.setDefaultFont(self.font())
        doc.setDocumentMargin(0)
        doc.setPlainText(self.text())
        doc.setTextWidth(width)
        return int(round(doc.size().height()))

    def sizeHint(self):                        # noqa: N802
        w = self.width()
        if w > 0:
            return QSize(w, self.heightForWidth(w))
        return super().sizeHint()


class _ChipView:
    """把 ChoiceChips 里的某一项包装成只读的「单选按钮」接口。

    只实现 isChecked / setChecked 两个方法 —— 面板内部与测试都用这两个，
    不值得为兼容再造一整套 QRadioButton。
    """

    __slots__ = ("_panel", "_value")

    def __init__(self, panel, value: str):
        self._panel = panel
        self._value = value

    def isChecked(self) -> bool:  # noqa: N802 - 对齐 Qt 命名
        return self._panel.chips.value() == self._value

    def setChecked(self, on: bool) -> None:  # noqa: N802
        if on:
            self._panel.chips.setValue(self._value)
            self._panel._on_mode_changed()


class SplitRulePanel(QWidget):
    """TXT 分章规则面板。

    只有三个选项：

      智能识别（默认）  由 txtconv.detect_headings 把所有标题族各切一遍，
                        按「序号连续性 / 字数均匀度 / 章节数合理性 / 标题写法
                        统一性 / 正文覆盖率」五维结构评分挑最像一本书的那套。
      按字数均分        显式指定，不猜标题。
      整段不切分        整篇一章。

    「LLM 辅助 / 高级选项（自定义标题规则）」是次要开关，排在分段控件
    同一行的最右侧 —— 它们不占额外的行，切换切法时面板高度也不变。

    「自定义标题规则」收进折叠的高级区：智能识别失败时才有必要用。
    以前那套「简易规则（前缀+数字类型+单位+行首空格+附加规则）+ 正则表达式」
    六个互相耦合的控件全部删掉了 —— 它们只解决同一个问题（这行是不是标题），
    而这个问题现在由程序自己判断。
    """

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        import txtconv  # 只用于构造规则对象
        self._txtconv = txtconv

        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)      # 由 _add_gap 逐段控制，避免各处间距不一致

        def gap(px: int) -> None:
            v.addSpacing(px)

        # ---- 唯一的一行：切法 + 参数 + 附加开关 ----
        #
        # 这一行同时装三样东西，因为它们都是「本次切法」的输入，而且都是 36px 高：
        #
        #   左：分段控件（智能识别 / 按字数均分 / 整段不切分）
        #   中：「每章约 [4000 字]」，只在按字数时出现，就在它所修饰的选项右边
        #   右：「LLM 辅助 ● ⚙   > 高级选项」—— 次要开关，靠右收尾
        #
        # 以前附加开关独占一整行（36px）外加它上方的 14px 间距，而说明文字
        # 又单独一行 —— 那一整行加间距 50px 全部落在说明与「段落模式」之间，
        # 就是反复出现的那块空白。收进同一行后它彻底消失：
        # 三种切法下面板高度都是 56px，切换时界面不再上下跳。
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(12)
        self.chips = ChoiceChips(
            [("智能识别", "smart"), ("按字数均分", "size"), ("整段不切分", "none")],
            "smart",
            tip="智能识别：自动判断这本书的标题写法，并用结构自洽性验证")
        self.chips.changed.connect(self._on_chip_changed)
        top.addWidget(self.chips, 0, Qt.AlignLeft)

        self.size_row = QWidget()
        sr = QHBoxLayout(self.size_row)
        sr.setContentsMargins(0, 0, 0, 0)
        sr.setSpacing(8)
        sr.addWidget(self._muted("每章约"))
        self.size_spin = QSpinBox()
        self.size_spin.setRange(500, 20000)
        self.size_spin.setSingleStep(500)
        self.size_spin.setValue(4000)
        self.size_spin.setSuffix(" 字")
        # 宽度按 sizeHint 来：写死 104px 时「4000 字」加右侧箭头的空间不够，
        # 数字会被挤到左边贴着边框。留足内容 + 内边距的宽度。
        self.size_spin.setFixedWidth(132)
        # 高度必须钉死为「一行文字 + 轨道」的高度（36px），与分段控件一致。
        # 浮动高度会让整行在「按字数」模式下比另外两种模式高 4px，
        # 说明文字随之上下跳，看起来像字号变了。
        self.size_spin.setFixedHeight(36)
        self.size_spin.setAlignment(Qt.AlignCenter)
        self.size_spin.setToolTip("按字数均分时每章的目标字数")
        sr.addWidget(self.size_spin)
        self.size_row.setVisible(False)
        top.addWidget(self.size_row, 0, Qt.AlignVCenter)

        # ---- 附加开关（同一行最右侧）----
        #
        # 单独一个容器，隐藏时整块不参与布局，不会像 addSpacing 那样
        # 留下一段无主的间距。里面只有一个 QHBoxLayout，没有纵向间距。
        self.extras = QWidget()
        ex = QHBoxLayout(self.extras)
        ex.setContentsMargins(0, 0, 0, 0)
        ex.setSpacing(0)

        row3 = QHBoxLayout()
        row3.setSpacing(10)
        self.cb_llm = QCheckBox("LLM 辅助")
        self.cb_llm.setToolTip(
            "把候选标题交给大模型复核：剔除正文里的误判、补出没写「第X章」的短标题。\n"
            "仅复核标题行，正文不经过模型；未配置或调用失败时自动回退本地规则。")
        self.llm_dot = StatusDot()
        self.llm_dot.setToolTip("LLM 状态：绿=就绪，黄=未启用，红=配置有问题；悬停看详情")
        self.btn_llm = self._icon_btn(
            "settings", "LLM 设置：服务地址、模型、API Key、超时与重试",
            self._open_llm_settings, size=19)
        row3.addWidget(self.cb_llm)
        row3.addWidget(self.llm_dot)
        row3.addWidget(self.btn_llm)

        row3.addSpacing(16)
        self.adv_toggle = QPushButton("高级选项")
        self.adv_toggle.setObjectName("Ghost")
        self.adv_toggle.setCheckable(True)
        self.adv_toggle.setCursor(Qt.PointingHandCursor)
        self.adv_toggle.setIcon(icons.icon("chevron-right", COLORS["text_secondary"], 14))
        self.adv_toggle.setToolTip("自定义标题正则：智能识别不对时再手动指定")
        self.adv_toggle.toggled.connect(self._on_adv_toggled)
        row3.addWidget(self.adv_toggle)
        ex.addLayout(row3)

        # 开关靠右收尾：左边分段控件 + 参数占主位，次要开关不抢视线。
        # 这一行的伸缩只放在开关之前，分段控件与参数保持紧贴。
        top.addStretch(1)
        top.addWidget(self.extras, 0, Qt.AlignVCenter)
        v.addLayout(top)
        gap(6)

        # 说明：单独一行、一句话，跟在选项下面。
        # 放右侧同一行试过 —— 选项 + 参数 + 开关 + 说明超出宽度时会把
        # 分段控件挤成两行，比多一行更糟。注解放在被注解的东西下面最稳。
        self.mode_hint = _WrapLabel()
        self.mode_hint.setObjectName("FieldLabel")
        self.mode_hint.setContentsMargins(1, 0, 0, 0)
        v.addWidget(self.mode_hint)

        self.cb_llm.toggled.connect(self._on_llm_toggled)
        self._refresh_llm_hint()

        # ---- 高级选项内容（默认折叠）----
        # 与开关行之间的 10px 属于 adv_box 自己（内容边距），不属于面板：
        # 面板的间距是 0，任何挂在外面的 addSpacing 都会在 adv_box 折叠后
        # 变成面板底部一段无法解释的空白。
        self.adv_box = QWidget()
        row2 = QHBoxLayout(self.adv_box)
        row2.setContentsMargins(0, 10, 0, 0)
        row2.setSpacing(8)
        row2.addWidget(self._muted("自定义标题规则"))
        self.regex_edit = QLineEdit()
        self.regex_edit.setPlaceholderText(r"每命中一行即一章，例如 ^\s*第[一二三四五六七八九十\d]+章")
        self.regex_edit.setToolTip("填了就用它取代智能识别；留空则用智能识别")
        row2.addWidget(self.regex_edit, 1)
        btn_regex = self._icon_btn(
            "file-import", "从文件导入：读取文件中的正则表达式并填入左侧输入框",
            lambda: self._load_pattern(self.regex_edit), size=18)
        row2.addWidget(btn_regex)
        self.adv_box.setVisible(False)
        v.addWidget(self.adv_box)

        # 正则：把敲过的写进补全候选（本地记忆）
        self._attach_history(self.regex_edit, "regex")

        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color:%s;" % COLORS["danger"])
        self.error_label.setVisible(False)
        v.addWidget(self.error_label)

        self.regex_edit.textChanged.connect(self._on_text_changed)
        self.size_spin.valueChanged.connect(self._on_text_changed)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self._autosave)

        self._on_mode_changed()
        self._ready = True
        self._restore_last()
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)

    def sizeHint(self):
        # 说明文字自动换行，高度取决于当前宽度：按实际可用宽度算。
        # 否则 sizeHint 会用一个很窄的假定宽度，把说明行算成好几行，
        # 父级预留的高度就远超实际所需（表现为面板下方一大片空白）。
        w = self.width()
        if w > 0 and self.hasHeightForWidth():
            h = self.heightForWidth(w)
            if h > 0:
                return QSize(w, h)
        lay = self.layout()
        return lay.sizeHint() if lay is not None else super().sizeHint()

    def minimumSizeHint(self):
        lay = self.layout()
        return lay.minimumSize() if lay is not None else super().minimumSizeHint()

    # -- 内部 ------------------------------------------------------------
    def _icon_btn(self, icon_name: str, tip: str, slot, size: int = 16) -> QPushButton:
        """面板里的纯图标按钮：文字一律进 tooltip，省掉横向空间"""
        b = QPushButton()
        b.setObjectName("IconButton")
        b.setFixedSize(30, 30)
        b.setIcon(icons.icon(icon_name, COLORS["text_secondary"], size))
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.clicked.connect(slot)
        return b

    def _muted(self, text: str) -> QLabel:
        lb = QLabel(text)
        lb.setObjectName("FieldLabel")
        return lb

    def _load_pattern(self, target: QLineEdit) -> None:
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(self, "选择规则文件", "", "文本 (*.txt);;所有文件 (*)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                lines = [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]
        except OSError as exc:
            self.error_label.setText("读取失败：%s" % exc)
            self.error_label.setVisible(True)
            return
        if lines:
            target.setText("|".join(lines) if len(lines) > 1 else lines[0])

    #: 每种切法下面那行说明。
    #:
    #: 一句话，不超过 20 字 —— 三个选项的选择本身很轻，配一段三四行、
    #: 带括号举例的长句子会把简单的选择压成「需要阅读理解」。
    #: 细节放 tooltip，需要的人自己看。
    MODE_HINTS = {
        "smart": "自动识别标题写法，并校验结构是否自洽",
        "size": "不判断标题，按字数均分",
        "none": "整篇作为一章，不切分",
    }

    def _mode(self) -> str:
        """当前切法：smart / regex / size / none。

        高级区里填了正则 → regex（用户显式覆盖智能识别）。
        """
        base = self.chips.value() or "smart"
        if base in ("size", "none"):
            return base
        if self.regex_edit.text().strip():
            return "regex"
        return "smart"

    def _on_chip_changed(self, _value: str) -> None:
        self._on_mode_changed()

    def _on_adv_toggled(self, on: bool) -> None:
        self.adv_box.setVisible(bool(on))
        # 箭头跟着翻转，让「能展开 / 已展开」这件事本身有视觉反馈
        self.adv_toggle.setIcon(icons.icon(
            "chevron-down" if on else "chevron-right", COLORS["text_secondary"], 14))
        self.updateGeometry()
        self.changed.emit()

    def _on_mode_changed(self, *_):
        mode = self._mode()
        base = self.chips.value() or "smart"
        self.mode_hint.setText(self.MODE_HINTS.get(base, ""))
        # 字数输入只在「按字数均分」时出现，紧挨着它修饰的那个选项
        self.size_row.setVisible(base == "size")
        self.adv_toggle.setVisible(base in ("smart", "regex"))
        # 「按字数 / 整段」是显式指定的切法，LLM 与高级正则都不参与 ——
        # 这一组开关整块隐藏。它现在和分段控件同一行，隐藏它只会让
        # 那一行右侧空出来，面板高度不变（三种切法都是 56px）。
        extras_ok = base in ("smart", "regex")
        self.extras.setVisible(extras_ok)
        self.cb_llm.setEnabled(extras_ok)
        self.btn_llm.setEnabled(extras_ok)
        self.updateGeometry()
        self._refresh_llm_hint()          # 圆点也跟着置灰
        self._validate()

    # -- LLM 辅助识别 ----------------------------------------------------
    def _on_llm_toggled(self, on: bool) -> None:
        self._refresh_llm_hint()
        self.changed.emit()

    def _llm_config(self):
        try:
            import llmseg  # type: ignore
        except ImportError:
            return None
        try:
            return llmseg.LLMOptions.load()
        except Exception:  # pragma: no cover - 配置异常不该拖垮面板
            return None

    def _refresh_llm_hint(self) -> None:
        """LLM 状态灯：红=配置有问题，黄=未启用或当前切分方式不适用，绿=就绪"""
        cfg = self._llm_config()
        if cfg is None or not self.cb_llm.isEnabled():
            self.llm_dot.setLevel("off")
            self.llm_dot.setToolTip("当前切分方式（按字数 / 整段）不使用 LLM")
            return
        if not self.cb_llm.isChecked():
            self.llm_dot.setLevel("warn")
            self.llm_dot.setToolTip("未启用：勾选后将候选标题交由大模型复核（正文不经过模型）")
            return
        import dataclasses
        problem = dataclasses.replace(cfg, enabled=True).problem()   # 运行时会强制 enabled，忽略该位
        if problem:
            self.llm_dot.setLevel("error")
            self.llm_dot.setToolTip("配置有误：%s（请点击「设置」修改）" % problem)
        else:
            self.llm_dot.setLevel("ok")
            self.llm_dot.setToolTip("就绪 · 模型 %s\n候选标题行交模型复核，正文不经过模型；"
                                    "失败自动回退本地规则" % (cfg.model or "未选模型"))

    def _open_llm_settings(self) -> None:
        from .dialogs import LLMSettingsDialog
        dlg = LLMSettingsDialog(self)
        dlg.exec()
        if dlg.enabled() and not self.cb_llm.isChecked():
            self.cb_llm.setChecked(True)
        self._refresh_llm_hint()

    def llm_options(self):
        """给 split_chapters 用的 LLM 选项；没勾选返回 None（行为与原逻辑一致）"""
        if not self.cb_llm.isChecked():
            return None
        cfg = self._llm_config()
        if cfg is None:
            return None
        cfg.enabled = True
        return cfg

    def _on_text_changed(self, *_):
        self._validate()
        self._touch()

    def _validate(self) -> bool:
        import re
        pattern = self.regex_edit.text()
        if pattern.strip():
            try:
                re.compile(pattern)
            except re.error as exc:
                self.error_label.setText("正则无效：%s" % exc)
                self.error_label.setVisible(True)
                self.changed.emit()
                return False
        self.error_label.setVisible(False)
        self.changed.emit()
        return True

    # -- 本地记忆：预设 / 上次设置 / 输入历史 -----------------------------
    def params(self) -> dict:
        """当前这套规则（用于记住上次）。

        只存三个真正还在生效的键；旧的 simple/indent/prefix/numerals/unit/
        extra/builtin 已随 UI 一起删掉，但老的 QSettings 里可能还有，
        set_params 会安全忽略。
        """
        return {"mode": self._mode(),
                "pattern": self.regex_edit.text().strip(),
                "size": self.size_spin.value()}

    def set_params(self, params: dict) -> None:
        p = dict(splitmem.DEFAULT_PARAMS, **(params or {}))
        self._loading = True
        try:
            mode = str(p.get("mode") or "smart")
            # 旧版模式迁移：simple / regex 一律落到「智能识别 + 自定义正则」
            pattern = str(p.get("pattern") or p.get("extra") or "")
            if mode not in ("smart", "regex", "size", "none"):
                mode = "smart"
            if mode in ("smart", "regex") and not pattern and p.get("prefix"):
                # 老 simple 规则的 prefix/unit 组合还原成正则，用户数据不丢
                prefix = str(p.get("prefix") or "第")
                unit = str(p.get("unit") or "章")
                if prefix or unit:
                    pattern = r"^\s*%s\s*[0-9零〇一二三四五六七八九十百千万两]{1,8}\s*%s" % (
                        re.escape(prefix), re.escape(unit))
            self.chips.setValue("size" if mode == "size" else
                                "none" if mode == "none" else "smart")
            self.regex_edit.setText(pattern)
            self.regex_edit.setCursorPosition(0)   # 长正则从开头显示，别让人只看到尾巴
            try:
                self.size_spin.setValue(int(p.get("size") or 4000))
            except (TypeError, ValueError):
                pass
        finally:
            self._loading = False
        self._on_mode_changed()

    def _touch(self) -> None:
        """输入变化后延迟保存一次，避免每次按键都写入配置"""
        timer = getattr(self, "_save_timer", None)
        if timer is not None and getattr(self, "_ready", False):
            timer.start()

    def _autosave(self) -> None:
        try:
            splitmem.save_last(self.params())
        except Exception:  # pragma: no cover - 存不下也不该影响使用
            pass

    def _restore_last(self) -> None:
        try:
            last = splitmem.load_last()
        except Exception:  # pragma: no cover
            last = None
        self.set_params(last or splitmem.DEFAULT_PARAMS)

    def _attach_history(self, edit, kind: str) -> None:
        """把敲过的规则记进补全候选（本地记忆，下次直接选）"""
        comp = QCompleter(splitmem.load_history(kind), edit)
        comp.setCaseSensitivity(Qt.CaseInsensitive)
        comp.setMaxVisibleItems(8)
        edit.setCompleter(comp)

        def remember():
            value = edit.text().strip()
            if not value:
                return
            items = splitmem.push_history(kind, value)
            comp.setModel(QStringListModel(items, comp))

        edit.editingFinished.connect(remember)

    # -- 对外 ------------------------------------------------------------
    # 兼容层：老代码/测试里用 rb_smart.isChecked() 判断当前切法。
    # 现在选择由 ChoiceChips 承担，这里提供只读视图，避免调用点散落改。
    @property
    def rb_smart(self):
        return _ChipView(self, "smart")

    @property
    def rb_size(self):
        return _ChipView(self, "size")

    @property
    def rb_none(self):
        return _ChipView(self, "none")

    def rules(self):
        return self._txtconv.SplitRules(
            mode=self._mode(),
            pattern=self.regex_edit.text().strip(),
            size=self.size_spin.value())

    def is_valid(self) -> bool:
        return self._validate()

    def setVisible(self, visible: bool) -> None:  # noqa: N802
        super().setVisible(visible)
