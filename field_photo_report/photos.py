# SPDX-License-Identifier: GPL-2.0-or-later
"""Find photos, read what they know about themselves, and list problems.

Functions marked "main thread" read layers. Everything else only touches
files and is safe to run in a background task.
"""

import json
import mmap
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, List, Optional, Tuple
from urllib.parse import unquote

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsExifTools,
    QgsExpression,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsFeatureRequest,
    QgsPointXY,
    QgsProject,
    QgsVariantUtils,
)
from qgis.PyQt.QtCore import (
    QDate,
    QDateTime,
    QLocale,
    QSize,
    Qt,
    QTime,
)
from qgis.PyQt.QtGui import QImage, QImageReader, QPainter

OK = 'ok'
EMPTY = 'empty'
MISSING = 'missing'
UNREADABLE = 'unreadable'
HEIC = 'heic'
ONLINE = 'online'

PROBLEM_TITLES = {
    EMPTY: 'No photo recorded',
    MISSING: 'File not found',
    UNREADABLE: 'File cannot be read',
    HEIC: 'HEIC photo',
    ONLINE: 'Web address',
}
NO_POSITION_TITLE = 'No position (GPS)'

JPEG_EXTENSIONS = ('.jpg', '.jpeg', '.jpe', '.jfif')
HEIC_EXTENSIONS = ('.heic', '.heif', '.hif')
HEIC_BRANDS = (b'heic', b'heix', b'hevc', b'hevx', b'heim', b'heis',
               b'mif1', b'msf1')

ORDER_SOURCE = 'source'
ORDER_TIME = 'time'
ORDER_VALUE = 'value'

COORDS_WGS84 = 'wgs84'
COORDS_DMS = 'dms'
COORDS_PROJECT = 'project'

WGS84 = 'EPSG:4326'


@dataclass
class Photo:
    """One photo of the report."""
    raw: str = ''
    path: str = ''
    label: str = ''
    caption: str = ''
    group: str = ''
    order_value: Any = None
    position: Optional[Tuple[float, float]] = None  # longitude, latitude
    taken: Optional[QDateTime] = None
    status: str = OK
    problem: str = ''
    coordinates: str = ''
    number: int = 0

    @property
    def usable(self):
        return self.status == OK

    def date_text(self):
        if self.taken is None:
            return ''
        return QLocale().toString(self.taken, 'd MMM yyyy, HH:mm')


@dataclass
class LayerSource:
    """What to read from a point layer."""
    layer: Any = None
    photo_field: str = ''
    base_folder: str = ''
    caption: str = ''
    order: str = ''
    group: str = ''
    selected_only: bool = False


@dataclass
class ReportOptions:
    """What the report looks like."""
    title: str = 'Photo report'
    page: str = 'A4'
    dpi: int = 150
    coordinates: str = COORDS_WGS84
    order_by: str = ORDER_SOURCE
    placeholders: bool = False


# ---------------------------------------------------------------- values

def is_null(value):
    if value is None or QgsVariantUtils.isNull(value):
        return True
    return isinstance(value, float) and value != value


def value_to_text(value):
    """Turn a field or expression value into text for a client."""
    if is_null(value):
        return ''
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    if isinstance(value, QDateTime):
        return QLocale().toString(value, 'd MMM yyyy, HH:mm')
    if isinstance(value, QDate):
        return QLocale().toString(value, 'd MMM yyyy')
    if isinstance(value, QTime):
        return value.toString('HH:mm')
    if isinstance(value, float):
        return '{:.10g}'.format(value)
    if isinstance(value, (list, tuple)):
        return ', '.join(t for t in (value_to_text(v) for v in value) if t)
    return clean_text(str(value))


def clean_text(text):
    """Keep line breaks, drop characters that break PDF and XML."""
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = ''.join(c if c == '\n' or ord(c) >= 32 else ' ' for c in text)
    text = ''.join(c for c in text if not 0xD800 <= ord(c) <= 0xDFFF
                   and ord(c) not in (0xFFFE, 0xFFFF))
    return text.strip()


def natural_key(text):
    """Sort "photo 2" before "photo 10"."""
    parts = re.split(r'([0-9]+)', text.casefold())
    return [(0, int(p), '') if p.isascii() and p.isdecimal() else (1, 0, p)
            for p in parts if p]


def order_key(value):
    if is_null(value):
        return (3, 0, [])
    if isinstance(value, (bool, int, float)):
        return (0, value, [])
    if isinstance(value, QDateTime):
        return (1, value.toMSecsSinceEpoch(), [])
    if isinstance(value, QDate):
        return (1, QDateTime(value, QTime(0, 0)).toMSecsSinceEpoch(), [])
    if isinstance(value, QTime):
        return (1, value.msecsSinceStartOfDay(), [])
    return (2, 0, natural_key(str(value)))


# ----------------------------------------------------------------- paths

def split_paths(value):
    """Return the photo paths in one field value.

    Apps write a plain path, a list, a JSON list, or several paths with
    line breaks or semicolons between them.
    """
    if is_null(value):
        return []
    if isinstance(value, (list, tuple)):
        found = []
        for item in value:
            found.extend(split_paths(item))
        return found
    text = str(value).strip()
    if text.startswith('[') and text.endswith(']'):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, list):
            return split_paths([d for d in data if isinstance(d, str)])
    if len(text) > 2 and text.startswith('{') and text.endswith('}'):
        text = text[1:-1].replace(',', '\n')
    parts = [p.strip().strip('"').strip()
             for p in re.split(r'[\r\n;]+', text)]
    return [p for p in parts if p]


def _spellings(path):
    """The same path as other systems write accents and separators."""
    options = [path]
    if '\\' in path:
        options.append(path.replace('\\', '/'))
    for option in list(options):
        for form in ('NFC', 'NFD'):
            other = unicodedata.normalize(form, option)
            if other not in options:
                options.append(other)
    return options


def resolve_path(raw, folders, chosen=''):
    """Find the file for a stored path. Returns (path, found)."""
    text = raw
    if text.lower().startswith('file:'):
        text = unquote(re.sub(r'^file:/*', '/', text, flags=re.IGNORECASE))
        if re.match(r'^/[A-Za-z]:', text):
            text = text[1:]
    first = ''
    for option in _spellings(text):
        if os.path.isabs(option):
            candidates = [option]
        else:
            candidates = [os.path.join(f, option) for f in folders if f]
        for candidate in candidates:
            candidate = os.path.normpath(candidate)
            first = first or candidate
            if os.path.isfile(candidate):
                return candidate, True
    if chosen:
        # The user picked the photo folder itself, or the project was moved.
        name = re.split(r'[\\/]', text)[-1]
        for option in _spellings(name) if name else []:
            candidate = os.path.join(chosen, option)
            if os.path.isfile(candidate):
                return os.path.normpath(candidate), True
    return first or text, False


# --------------------------------------------------------------- sources

class ExpressionProblem(Exception):
    """An expression cannot be used. The message is for the user."""


class _Evaluator:
    """Evaluate a field name or expression for the features of a layer."""

    def __init__(self, layer, text, what):
        self.layer = layer
        self.what = what
        self.cache = None
        self.field = ''
        self.expression = None
        text = (text or '').strip()
        if not text:
            return
        if layer.fields().lookupField(text) >= 0:
            self.field = text
            return
        expression = QgsExpression(text)
        if expression.hasParserError():
            raise ExpressionProblem(
                'The {} is not a valid expression: {}'.format(
                    what, expression.parserErrorString().strip()))
        if expression.isField():
            name = expression.rootNode().name()
            if layer.fields().lookupField(name) >= 0:
                self.field = name
                return
        # QGIS would treat a misspelled field as an empty value.
        missing = sorted(
            name for name in expression.referencedColumns()
            if name != QgsFeatureRequest.ALL_ATTRIBUTES
            and layer.fields().lookupField(name) < 0)
        if missing:
            raise ExpressionProblem(
                'The {} uses a field that is not in the layer: {}'.format(
                    what, ', '.join(missing)))
        self.context = QgsExpressionContext(
            QgsExpressionContextUtils.globalProjectLayerScopes(layer))
        expression.prepare(self.context)
        self.expression = expression

    def value(self, feature):
        if self.field:
            return feature.attribute(
                self.layer.fields().lookupField(self.field))
        if self.expression is None:
            return None
        self.context.setFeature(feature)
        result = self.expression.evaluate(self.context)
        if self.expression.hasEvalError():
            raise ExpressionProblem('The {} gave an error: {}'.format(
                self.what, self.expression.evalErrorString().strip()))
        return result

    def label(self, feature):
        """The value as QGIS shows it: coded values become their labels."""
        value = self.value(feature)
        if is_null(value) or not self.field:
            return value_to_text(value)
        index = self.layer.fields().lookupField(self.field)
        setup = self.layer.editorWidgetSetup(index)
        if setup.type() not in ('ValueMap', 'ValueRelation',
                                'RelationReference'):
            return value_to_text(value)
        formatter = QgsApplication.fieldFormatterRegistry().fieldFormatter(
            setup.type())
        if self.cache is None:
            self.cache = formatter.createCache(
                self.layer, index, setup.config())
        return value_to_text(formatter.representValue(
            self.layer, index, setup.config(), self.cache, value))


def layer_folders(layer, base_folder):
    """Folders that relative paths may start from, in order."""
    folders = [base_folder] if base_folder else []
    project = QgsProject.instance().homePath()
    if project and project not in folders:
        folders.append(project)
    source = layer.source().split('|')[0]
    if source.startswith('file://'):
        source = unquote(source[7:].split('?')[0])
    if os.path.isfile(source):
        parent = os.path.dirname(source)
        if parent not in folders:
            folders.append(parent)
    return folders


def photos_from_layer(source):
    """Main thread. Read the photo list from a layer."""
    layer = source.layer
    caption = _Evaluator(layer, source.caption, 'caption')
    order = _Evaluator(layer, source.order, 'order')
    group = _Evaluator(layer, source.group, 'grouping')
    folders = layer_folders(layer, source.base_folder)
    transform = QgsCoordinateTransform(
        layer.crs(), QgsCoordinateReferenceSystem(WGS84),
        QgsProject.instance())
    has_position = layer.isSpatial() and layer.crs().isValid()
    index = layer.fields().lookupField(source.photo_field)
    if source.selected_only:
        features = layer.getSelectedFeatures()
    else:
        features = layer.getFeatures()

    photos = []
    for feature in features:
        position = None
        geometry = feature.geometry()
        if has_position and not geometry.isNull() and not geometry.isEmpty():
            try:
                point = transform.transform(geometry.centroid().asPoint())
                position = (point.x(), point.y())
            except (QgsCsException, ValueError, TypeError):
                position = None
        values = {
            'caption': caption.label(feature),
            'group': group.label(feature),
            'order_value': order.value(feature),
            'position': position,
        }
        paths = split_paths(feature.attribute(index))
        if not paths:
            photos.append(Photo(
                label='Feature {}'.format(feature.id()), status=EMPTY,
                problem='The photo field is empty.', **values))
        for raw in paths:
            photo = Photo(raw=raw, label=raw, **values)
            if re.match(r'^(https?|ftp|s3)://', raw, re.IGNORECASE):
                photo.status = ONLINE
                photo.problem = ('This is a web address. Download the photo '
                                 'and store its file path.')
            else:
                photo.path = resolve_path(
                    raw, folders, source.base_folder)[0]
            photos.append(photo)
    return photos


def photos_from_folder(folder, subfolders=False, cancelled=lambda: False):
    """List the photos in a folder, in natural name order."""
    photos = []
    for root, names, files in os.walk(folder):
        if cancelled():
            break
        names[:] = sorted((n for n in names if not n.startswith('.')),
                          key=natural_key) if subfolders else []
        relative = os.path.relpath(root, folder)
        group = '' if relative == '.' else relative.replace(os.sep, '/')
        for name in sorted(files, key=natural_key):
            extension = os.path.splitext(name)[1].lower()
            # macOS writes hidden "._photo.jpg" files on USB drives.
            if name.startswith('.') or extension not in (
                    JPEG_EXTENSIONS + HEIC_EXTENSIONS):
                continue
            path = os.path.join(root, name)
            photos.append(Photo(
                raw=name, path=path, group=group, order_value=name,
                label=os.path.relpath(path, folder)))
    return photos


# ----------------------------------------------------------------- files

def _looks_heic(head, path):
    if head[4:8] == b'ftyp':
        return head[8:12] in HEIC_BRANDS
    return (path.lower().endswith(HEIC_EXTENSIONS)
            and not head.startswith(b'\xff\xd8'))


def jpeg_is_complete(path):
    """False when a JPEG file stops before its end marker.

    A broken sync or copy leaves such files. Image readers show them with a
    gray area and do not report an error.
    """
    with open(path, 'rb') as handle:
        try:
            data = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        except (ValueError, OSError):
            return False
        with data:
            size = len(data)
            position = 2
            while position + 4 <= size:
                if data[position] != 0xFF:
                    return data.find(b'\xff\xd9', position) >= 0
                marker = data[position + 1]
                if marker == 0xFF:
                    position += 1
                    continue
                if marker == 0xD9:
                    return True
                if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                    position += 2
                    continue
                position += 2 + int.from_bytes(
                    data[position + 2:position + 4], 'big')
                if marker == 0xDA:
                    return data.find(b'\xff\xd9', position) >= 0
            return False


def _is_turned(reader):
    transformation = reader.transformation()
    return bool(int(getattr(transformation, 'value', transformation)) & 4)


def load_image(path, max_width, max_height):
    """Read a photo upright and no larger than needed.

    Returns (image, ''), or (None, reason).
    """
    reader = QImageReader(path)
    reader.setDecideFormatFromContent(True)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and not size.isEmpty():
        box = QSize(max(1, int(max_width)), max(1, int(max_height)))
        if _is_turned(reader):
            box.transpose()
        if size.width() > box.width() or size.height() > box.height():
            target = size.scaled(box, Qt.AspectRatioMode.KeepAspectRatio)
            reader.setScaledSize(target.expandedTo(QSize(1, 1)))
    image = reader.read()
    if image.isNull():
        return None, reader.errorString() or 'Unknown image error.'
    if image.hasAlphaChannel():
        flat = QImage(image.size(), QImage.Format.Format_RGB32)
        flat.fill(Qt.GlobalColor.white)
        painter = QPainter(flat)
        painter.drawImage(0, 0, image)
        painter.end()
        image = flat
    elif image.format() != QImage.Format.Format_RGB32:
        image = image.convertToFormat(QImage.Format.Format_RGB32)
    return image, ''


def _to_datetime(value):
    if isinstance(value, QDateTime):
        return value if value.isValid() else None
    if isinstance(value, datetime):
        value = value.strftime('%Y:%m:%d %H:%M:%S')
    elif isinstance(value, date):
        value = value.strftime('%Y:%m:%d 00:00:00')
    match = re.match(
        r'\s*(\d{4})[:\-/.](\d\d)[:\-/.](\d\d)[ T]+(\d\d):(\d\d)(?::(\d\d))?',
        str(value or ''))
    if not match:
        return None
    year, month, day, hour, minute, second = (
        int(g or 0) for g in match.groups())
    result = QDateTime(QDate(year, month, day), QTime(hour, minute, second))
    return result if result.isValid() else None


def read_exif(path):
    """Returns (time taken, (longitude, latitude), description)."""
    taken = None
    for tag in ('Exif.Photo.DateTimeOriginal',
                'Exif.Photo.DateTimeDigitized',
                'Exif.Image.DateTime'):
        value = QgsExifTools.readTag(path, tag)
        if not is_null(value):
            taken = _to_datetime(value)
        if taken is not None:
            break
    position = None
    point, valid = QgsExifTools.getGeoTag(path)
    if valid:
        longitude, latitude = point.x(), point.y()
        # Cameras without a fix write 0, 0.
        if (abs(longitude) <= 180 and abs(latitude) <= 90
                and (abs(longitude) > 1e-9 or abs(latitude) > 1e-9)):
            position = (longitude, latitude)
    description = QgsExifTools.readTag(path, 'Exif.Image.ImageDescription')
    return taken, position, value_to_text(description)


def inspect_file(path):
    """Returns (status, problem, time taken, position, description)."""
    def problem(status, text):
        return status, text, None, None, ''

    try:
        if os.path.getsize(path) == 0:
            return problem(UNREADABLE, 'The file is empty (0 bytes).')
        with open(path, 'rb') as handle:
            head = handle.read(16)
        if head.startswith(b'\xff\xd8') and not jpeg_is_complete(path):
            return problem(
                UNREADABLE,
                'The file is cut off. Copy it again from the device.')
    except OSError as error:
        return problem(UNREADABLE, 'The file cannot be opened: {}'.format(
            error.strerror))
    image, reason = load_image(path, 160, 160)
    if image is None:
        if _looks_heic(head, path):
            return problem(
                HEIC,
                'This QGIS cannot read HEIC photos. Save it as JPG first.')
        return problem(UNREADABLE, 'Not a usable photo. {}'.format(reason))
    details = read_exif(path)
    note = ''
    if _looks_heic(head, path) and None in details[:2]:
        note = ('QGIS can show this HEIC photo, but found no date or no '
                'position in it. Save it as JPG to keep them.')
    return (OK, note) + details


def check_photo(photo, caption_from='', cache=None):
    """Fill in status, time and position from the file."""
    if photo.status != OK:
        return
    path = photo.path
    if not os.path.isfile(path):
        photo.status = MISSING
        photo.problem = ('This is a folder, not a photo: {}'
                         if os.path.isdir(path) else 'Looked for {}'
                         ).format(path)
        return
    cache = {} if cache is None else cache
    stat = os.stat(path)
    key = (path, stat.st_mtime_ns, stat.st_size)
    if key not in cache:
        cache[key] = inspect_file(path)
    photo.status, photo.problem, photo.taken, position, text = cache[key]
    if photo.position is None:
        photo.position = position
    if caption_from == 'name':
        photo.caption = os.path.splitext(os.path.basename(path))[0]
    elif caption_from == 'description':
        photo.caption = text


def check_photos(photos, progress=lambda share: None,
                 cancelled=lambda: False, caption_from='', cache=None):
    """Check every photo. Files in the cache are not read again."""
    for index, photo in enumerate(photos):
        if cancelled():
            break
        check_photo(photo, caption_from, cache)
        progress((index + 1) / len(photos))
    return photos


# --------------------------------------------------------------- report

def _dms(value, positive, negative):
    tenths = int(round(abs(value) * 36000))
    degrees, rest = divmod(tenths, 36000)
    minutes, rest = divmod(rest, 600)
    return '{}°{:02d}′{:04.1f}″ {}'.format(
        degrees, minutes, rest / 10, positive if value >= 0 else negative)


def coordinate_text(position, mode, transform=None):
    if position is None:
        return 'No position recorded'
    longitude, latitude = position
    if mode == COORDS_DMS:
        return '{}, {}'.format(_dms(latitude, 'N', 'S'),
                               _dms(longitude, 'E', 'W'))
    if mode == COORDS_PROJECT and transform is not None:
        crs = transform.destinationCrs()
        name = crs.authid() or crs.description()
        try:
            point = transform.transform(QgsPointXY(longitude, latitude))
        except QgsCsException:
            return 'Position is outside {}'.format(name)
        if crs.mapUnits() == Qgis.DistanceUnit.Degrees:
            return '{:.5f}, {:.5f} ({})'.format(point.y(), point.x(), name)
        return 'E {:.1f}, N {:.1f} ({})'.format(point.x(), point.y(), name)
    return '{:.5f}° {}, {:.5f}° {}'.format(
        abs(latitude), 'N' if latitude >= 0 else 'S',
        abs(longitude), 'E' if longitude >= 0 else 'W')


def report_photos(photos, options):
    """Main thread. Choose, sort and number the photos of the report."""
    chosen = [p for p in photos if p.usable or options.placeholders]
    if options.order_by == ORDER_TIME:
        chosen.sort(key=lambda p: (
            p.taken is None,
            p.taken.toMSecsSinceEpoch() if p.taken else 0))
    elif options.order_by == ORDER_VALUE:
        chosen.sort(key=lambda p: order_key(p.order_value))
    transform = None
    if options.coordinates == COORDS_PROJECT:
        crs = QgsProject.instance().crs()
        if crs.isValid():
            transform = QgsCoordinateTransform(
                QgsCoordinateReferenceSystem(WGS84), crs,
                QgsProject.instance())
    for number, photo in enumerate(chosen, 1):
        photo.number = number
        photo.coordinates = coordinate_text(
            photo.position, options.coordinates, transform)
    return chosen


def summary_line(photos):
    """For example "12 photos, 3 Mar 2026 to 5 Mar 2026"."""
    text = '1 photo' if len(photos) == 1 else '{} photos'.format(len(photos))
    days = sorted(p.taken.date().toJulianDay() for p in photos if p.taken)
    if not days:
        return text
    first, last = (
        QLocale().toString(QDate.fromJulianDay(d), 'd MMM yyyy')
        for d in (days[0], days[-1]))
    return '{}, {}'.format(
        text, first if first == last else '{} to {}'.format(first, last))


def problem_list(photos) -> List[Tuple[str, List[Photo]]]:
    """Problems by kind, in a fixed order."""
    result = []
    for status in (MISSING, UNREADABLE, HEIC, ONLINE, EMPTY):
        found = [p for p in photos if p.status == status
                 or (status == HEIC and p.usable and p.problem)]
        if found:
            result.append((PROBLEM_TITLES[status], found))
    found = [p for p in photos
             if p.usable and p.position is None and not p.problem]
    if found:
        result.append((NO_POSITION_TITLE, found))
    return result
