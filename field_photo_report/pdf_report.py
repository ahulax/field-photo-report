# SPDX-License-Identifier: GPL-2.0-or-later
"""Draw the photo report as a PDF. Safe to run in a background task."""

import os
import tempfile

from qgis.PyQt.QtCore import QMarginsF, QPointF, QRectF, QSizeF, Qt
from qgis.PyQt.QtGui import (
    QColor,
    QFont,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
)

from .photos import load_image, summary_line

FONTS = ['Arial', 'Helvetica', 'Liberation Sans', 'DejaVu Sans']
INK = QColor(28, 32, 36)
SOFT = QColor(96, 104, 112)
RULE = QColor(200, 205, 210)
PANEL = QColor(243, 244, 245)
LINE_BREAK = chr(0x2028)

PAGE_SIZES = {
    'A4': (QPageSize.PageSizeId.A4, 210.0, 297.0),
    'Letter': (QPageSize.PageSizeId.Letter, 215.9, 279.4),
}


class ReportError(Exception):
    """The report cannot be written. The message is for the user."""


class Cancelled(Exception):
    """The user stopped the export."""


def write_safely(path, write):
    """Write next to the target first, so a stop never leaves half a file."""
    folder = os.path.dirname(os.path.abspath(path))
    suffix = os.path.splitext(path)[1]
    try:
        handle, draft = tempfile.mkstemp(suffix, '.photo-report-', folder)
        os.close(handle)
    except OSError as error:
        raise ReportError('Cannot write to the folder {}. {}'.format(
            folder, error.strerror)) from error
    try:
        write(draft)
        try:
            mask = os.umask(0)
            os.umask(mask)
            os.chmod(draft, 0o666 & ~mask)
            os.replace(draft, path)
        except OSError as error:
            raise ReportError(
                'Cannot save {}. If the file is open in another program, '
                'close it and try again. ({})'.format(
                    path, error.strerror)) from error
    finally:
        if os.path.exists(draft):
            os.remove(draft)


def detail_text(photo):
    """Date and coordinates. Lines break only between the two."""
    parts = (photo.date_text(), photo.coordinates)
    return '   '.join(p.replace(' ', chr(0xA0)) for p in parts if p)


class PdfReport:
    """Two photos on each page. The add-on changes the grid and adds maps."""

    columns = 1
    rows = 2
    margin = 18.0
    gap = 7.0
    footer_height = 9.0
    tight = False  # True: no empty band above and below wide photos

    def __init__(self, photos, options):
        self.photos = photos
        self.options = options
        self.warnings = []
        self.writer = None
        self.painter = None
        self.scale = 1.0
        size = PAGE_SIZES[options.page]
        self.page_width, self.page_height = size[1], size[2]
        self.caption_size = 10.5
        self.detail_size = 9.0

    # ------------------------------------------------------- page plan

    @property
    def per_page(self):
        return self.columns * self.rows

    def front_pages(self):
        return 0

    def page_count(self):
        return self.front_pages() + -(-len(self.photos) // self.per_page)

    # --------------------------------------------------------- writing

    def write(self, path, progress=lambda share: None,
              cancelled=lambda: False):
        """Write the PDF. Returns notes for the user."""
        if not self.photos:
            raise ReportError('There are no photos to put in the report.')
        write_safely(path, lambda draft: self._draw(
            draft, progress, cancelled))
        return self.warnings

    def _draw(self, path, progress, cancelled):
        self.writer = QPdfWriter(path)
        self.writer.setResolution(600)
        self.writer.setPageLayout(QPageLayout(
            QPageSize(PAGE_SIZES[self.options.page][0]),
            QPageLayout.Orientation.Portrait, QMarginsF(0, 0, 0, 0)))
        self.writer.setTitle(self.options.title)
        self.writer.setCreator('Field Photo Report')
        self.scale = 600 / 25.4
        self.painter = QPainter()
        if not self.painter.begin(self.writer):
            raise ReportError('Cannot write the PDF file.')
        try:
            self.painter.setRenderHints(
                QPainter.RenderHint.Antialiasing
                | QPainter.RenderHint.SmoothPixmapTransform)
            total = self.page_count()
            page = 0
            for page in range(self.front_pages()):
                if page:
                    self.writer.newPage()
                self.draw_front(page, self.draw_frame(page, total))
            page = self.front_pages()
            for start in range(0, len(self.photos), self.per_page):
                if page:
                    self.writer.newPage()
                body = self.draw_frame(page, total)
                page += 1
                for slot in range(self.per_page):
                    if cancelled():
                        raise Cancelled()
                    if start + slot >= len(self.photos):
                        break
                    self.draw_photo(self.photos[start + slot],
                                    self.cell(body, slot))
                    progress((start + slot + 1) / len(self.photos))
        finally:
            self.painter.end()

    # --------------------------------------------------------- drawing

    def rect(self, box):
        """Millimeters to device units."""
        return QRectF(box.x() * self.scale, box.y() * self.scale,
                      box.width() * self.scale, box.height() * self.scale)

    def font(self, size, bold=False):
        font = QFont()
        font.setFamilies(FONTS)
        font.setPointSizeF(size)
        font.setBold(bold)
        return font

    def lay_out(self, text, size, width, bold=0, max_height=None):
        """Break text into lines. Returns (layout, height in mm, cut).

        The first "bold" characters are bold.
        """
        layout = QTextLayout(text.replace('\n', LINE_BREAK),
                             self.font(size), self.writer)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        if bold:
            strong = QTextLayout.FormatRange()
            strong.start = 0
            strong.length = bold
            strong.format = QTextCharFormat()
            strong.format.setFontWeight(QFont.Weight.Bold)
            layout.setFormats([strong])
        height = 0.0
        cut = False
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width * self.scale)
            line.setPosition(QPointF(0, height))
            height += line.height() * 1.08
            after = (height + line.height()) / self.scale
            if max_height and after > max_height:
                cut = (line.textStart() + line.textLength()
                       < len(layout.text()))
                break
        layout.endLayout()
        return layout, height / self.scale, cut

    def draw_text(self, layout, x, y, color=INK):
        self.painter.setPen(color)
        layout.draw(self.painter, QPointF(x * self.scale, y * self.scale))

    def draw_line(self, text, size, box, align, color=SOFT):
        """One line of text, shortened with dots when it does not fit."""
        self.painter.setFont(self.font(size))
        self.painter.setPen(color)
        target = self.rect(box)
        text = self.painter.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideRight, int(target.width()))
        self.painter.drawText(
            target, align | Qt.AlignmentFlag.AlignVCenter, text)

    def draw_rule(self, y):
        self.painter.fillRect(self.rect(QRectF(
            self.margin, y, self.page_width - 2 * self.margin, 0.2)), RULE)

    def draw_frame(self, page, total):
        """Header and footer. Returns the free area in millimeters."""
        width = self.page_width - 2 * self.margin
        bottom = self.page_height - self.margin + 4
        self.draw_line('Page {} of {}'.format(page + 1, total), 8.5,
                       QRectF(self.margin, bottom - 5, width, 5),
                       Qt.AlignmentFlag.AlignRight)
        top = self.draw_header(page, self.margin - 3, width)
        return QRectF(self.margin, top, width,
                      bottom - self.footer_height - top)

    def draw_header(self, page, top, width):
        if page:
            self.draw_line(self.options.title.replace('\n', ' '), 8.5,
                           QRectF(self.margin, top, width, 5),
                           Qt.AlignmentFlag.AlignLeft)
            self.draw_rule(top + 6)
            return top + 10
        return self.draw_title(top, width)

    def draw_title(self, top, width):
        layout, height, cut = self.lay_out(
            self.options.title, 18, width, len(self.options.title), 34)
        if cut:
            self.warnings.append('The title is too long and was cut.')
        self.draw_text(layout, self.margin, top)
        top += height + 1
        self.draw_line(summary_line(self.photos), 9.5,
                       QRectF(self.margin, top, width, 5),
                       Qt.AlignmentFlag.AlignLeft)
        self.draw_rule(top + 7)
        return top + 11

    def draw_front(self, page, body):
        """For the add-on: pages before the photos."""

    def cell(self, body, slot):
        width = (body.width() - self.gap * (self.columns - 1)) / self.columns
        height = (body.height() - self.gap * (self.rows - 1)) / self.rows
        return QRectF(body.x() + (slot % self.columns) * (width + self.gap),
                      body.y() + (slot // self.columns) * (height + self.gap),
                      width, height)

    def side_size(self, box):
        """For the add-on: width and height of a map beside the text."""
        return QSizeF(0, 0)

    def draw_side(self, photo, box):
        """For the add-on: draw the map beside the text."""

    def draw_photo(self, photo, box):
        side = self.side_size(box)
        text_width = box.width()
        if side.width():
            text_width -= side.width() + 3
        details = detail_text(photo)
        name = 'Photo {}'.format(photo.number)
        caption = '{}  {}'.format(name, photo.caption).rstrip()

        # Long captions first take room from the photo, then get smaller.
        most = box.height() * 0.45
        size = self.caption_size
        while True:
            detail, detail_height, _cut = self.lay_out(
                details, self.detail_size, text_width)
            text, text_height, cut = self.lay_out(
                caption, size, text_width, len(name),
                most - detail_height - 1)
            if not cut or size <= 7:
                break
            size -= 0.5
        if cut:
            self.warnings.append(
                'The caption of photo {} is too long and was cut.'.format(
                    photo.number))
        strip = max(text_height + detail_height + 1, side.height())
        picture = QRectF(box.x(), box.y(), box.width(),
                         box.height() - strip - 2.5)
        top = self.draw_picture(photo, picture) + 2.5
        self.draw_text(text, box.x(), top)
        self.draw_text(detail, box.x(), top + text_height + 1, SOFT)
        if side.width():
            self.draw_side(photo, QRectF(
                box.right() - side.width(), top, side.width(),
                side.height()))

    def draw_picture(self, photo, box):
        """Draw the photo or an empty box. Returns the lower edge in mm."""
        image, reason = None, photo.problem
        if photo.usable:
            dots = self.options.dpi / 25.4
            image, reason = load_image(
                photo.path, box.width() * dots, box.height() * dots)
            if image is None:
                self.warnings.append(
                    'Photo {} could not be read any more: {}'.format(
                        photo.number, photo.label))
        if image is not None and self.tight:
            size = QSizeF(image.size()).scaled(
                box.size(), Qt.AspectRatioMode.KeepAspectRatio)
            box = QRectF(box.x(), box.y(), box.width(), size.height())
        self.painter.fillRect(self.rect(box), PANEL)
        if image is None:
            self.painter.setFont(self.font(9))
            self.painter.setPen(SOFT)
            self.painter.drawText(
                self.rect(box.adjusted(8, 4, -8, -4)),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                'Photo not available\n{}'.format(photo.label))
        else:
            self.draw_image(image, box)
        return box.bottom()

    def draw_image(self, image, box):
        """Draw an image in the middle of a box, whole and undistorted."""
        size = QSizeF(image.size()).scaled(
            box.size(), Qt.AspectRatioMode.KeepAspectRatio)
        self.painter.drawImage(self.rect(QRectF(
            box.x() + (box.width() - size.width()) / 2,
            box.y() + (box.height() - size.height()) / 2,
            size.width(), size.height())), image)
