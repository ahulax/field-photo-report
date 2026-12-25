# SPDX-License-Identifier: GPL-2.0-or-later
"""The report window."""

import os
import re

from qgis.core import Qgis, QgsApplication, QgsProject, QgsSettings
from qgis.gui import (
    QgsFieldComboBox,
    QgsFieldExpressionWidget,
    QgsFileWidget,
    QgsMapLayerComboBox,
)
from qgis.PyQt.QtCore import Qt, QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import constants
from . import photos as ph
from .pdf_report import Cancelled, PdfReport, ReportError
from .tasks import WorkTask

PRO_TEXT = (
    '<p>These options come with the Pro add-on, {price} once:</p>'
    '<ul style="margin-left:-20px">'
    '<li>Editable Word file (.docx)</li>'
    '<li>Numbered overview map and a small map for each photo, '
    'from your project layers</li>'
    '<li>1, 2, 4 or 6 photos on each page</li>'
    '<li>Logo and project header</li>'
    '<li>One report for each site, day or any other group</li>'
    '<li>Saved presets</li></ul>'
    '<p>Everything else in this window is free and has no limits.</p>')


def file_name(text, fallback='Photo report'):
    """A file name that works on Windows, macOS and Linux."""
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip(' .')[:100].strip(' .')
    if re.match(r'^(con|prn|aux|nul|com\d|lpt\d)$', text, re.IGNORECASE):
        text += '_'
    return text or fallback


class ReportDialog(QDialog):

    def __init__(self, iface, addon=None, addon_message='', parent=None):
        super().__init__(parent)
        self.iface = iface
        self.addon = addon
        self.job = None          # running task or add-on export
        self.cache = {}          # file checks that can be used again
        self.photos = []
        self.seen_problems = None
        self.saved_files = []
        self.pro_panel = None
        self.setWindowTitle(constants.PLUGIN_NAME)
        self.setObjectName('FieldPhotoReportDialog')
        self.resize(980, 700)

        form = QWidget()
        column = QVBoxLayout(form)
        column.setContentsMargins(0, 0, 8, 0)
        column.addWidget(self._build_source())
        column.addWidget(self._build_report())
        column.addWidget(self._build_pro(addon_message))
        column.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(form)
        self.form = form

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(scroll)
        split.addWidget(self._build_result())
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)
        split.setSizes([500, 460])
        for box in form.findChildren(QComboBox):
            box.setSizePolicy(QSizePolicy.Policy.Expanding,
                              QSizePolicy.Policy.Fixed)
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy
                                    .AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(8)
        # Never cut off the right side of the form.
        scroll.setMinimumWidth(
            form.minimumSizeHint().width()
            + scroll.verticalScrollBar().sizeHint().width() + 4)
        QVBoxLayout(self).addWidget(split)

        self.layer_box.layerChanged.connect(self._layer_changed)
        for button in (self.from_layer, self.from_folder):
            button.toggled.connect(self._mode_changed)
        self.order_box.currentIndexChanged.connect(self._mode_changed)
        if self.layer_box.currentLayer() is None:
            self.from_folder.setChecked(True)
        self._layer_changed(self.layer_box.currentLayer())
        self._mode_changed()
        self._set_busy(False)

    # ------------------------------------------------------------ build

    def _build_source(self):
        box = QGroupBox('Photos')
        layout = QFormLayout(box)
        self._grow(layout)
        self.from_layer = QRadioButton('Point layer')
        self.from_folder = QRadioButton('Folder of photos')
        self.from_layer.setChecked(True)
        row = QHBoxLayout()
        row.addWidget(self.from_layer)
        row.addWidget(self.from_folder)
        row.addStretch(1)
        layout.addRow('Take photos from', row)

        self.layer_box = QgsMapLayerComboBox()
        self.layer_box.setFilters(Qgis.LayerFilter.PointLayer)
        self.photo_field = QgsFieldComboBox()
        self.base_folder = QgsFileWidget()
        self.base_folder.setStorageMode(
            QgsFileWidget.StorageMode.GetDirectory)
        self.base_folder.lineEdit().setPlaceholderText('Project folder')
        self.base_folder.setToolTip(
            'Relative photo paths start here. Leave empty to use the folder '
            'of the project, then the folder of the layer file.')
        self.selected_only = QCheckBox('Selected points only')
        layout.addRow('Layer', self.layer_box)
        layout.addRow('Photo path field', self.photo_field)
        layout.addRow('Paths start in', self.base_folder)
        layout.addRow('', self.selected_only)

        self.photo_folder = QgsFileWidget()
        self.photo_folder.setStorageMode(
            QgsFileWidget.StorageMode.GetDirectory)
        self.subfolders = QCheckBox('Include subfolders')
        layout.addRow('Folder', self.photo_folder)
        layout.addRow('', self.subfolders)
        self.source_form = layout
        self.layer_rows = (self.layer_box, self.photo_field,
                           self.base_folder, self.selected_only)
        self.folder_rows = (self.photo_folder, self.subfolders)
        return box

    def _build_report(self):
        box = QGroupBox('Report')
        layout = QFormLayout(box)
        self._grow(layout)
        self.title_edit = QLineEdit('Photo report')
        self.caption_field = QgsFieldExpressionWidget()
        self.caption_field.setAllowEmptyFieldName(True)
        self.caption_box = QComboBox()
        self.caption_box.addItem('File name', 'name')
        self.caption_box.addItem('Description stored in the photo',
                                 'description')
        self.caption_box.addItem('No caption', '')
        self.order_box = QComboBox()
        self.order_box.addItem('As in the layer', ph.ORDER_SOURCE)
        self.order_box.addItem('Time taken', ph.ORDER_TIME)
        self.order_box.addItem('Field or expression', ph.ORDER_VALUE)
        self.order_field = QgsFieldExpressionWidget()
        self.order_field.setAllowEmptyFieldName(True)
        self.coordinates_box = QComboBox()
        self.coordinates_box.addItem('Latitude, longitude in degrees',
                                     ph.COORDS_WGS84)
        self.coordinates_box.addItem('Degrees, minutes, seconds',
                                     ph.COORDS_DMS)
        self.coordinates_box.addItem('Project coordinate system',
                                     ph.COORDS_PROJECT)
        self.page_box = QComboBox()
        self.page_box.addItems(['A4', 'Letter'])
        self.quality_box = QComboBox()
        self.quality_box.addItem('Small file for email', 110)
        self.quality_box.addItem('Standard', 150)
        self.quality_box.addItem('Sharp for printing', 240)
        self.quality_box.setCurrentIndex(1)
        self.placeholders = QCheckBox(
            'Keep a numbered empty box for photos with a problem')
        layout.addRow('Title', self.title_edit)
        layout.addRow('Caption', self.caption_field)
        layout.addRow('Caption', self.caption_box)
        layout.addRow('Order', self.order_box)
        layout.addRow('Order by', self.order_field)
        layout.addRow('Coordinates', self.coordinates_box)
        layout.addRow('Page size', self.page_box)
        layout.addRow('Photo quality', self.quality_box)
        layout.addRow('', self.placeholders)
        self.report_form = layout
        return box

    def _build_pro(self, message):
        if self.addon is not None:
            self.pro_panel = self.addon.create_panel(self)
            return self.pro_panel
        box = QGroupBox('Pro add-on (optional)')
        layout = QVBoxLayout(box)
        label = QLabel(message or PRO_TEXT.format(price=constants.PRO_PRICE))
        label.setWordWrap(True)
        layout.addWidget(label)
        self.buy_button = QPushButton(
            'Buy Pro, {}'.format(constants.PRO_PRICE))
        self.buy_button.setAutoDefault(False)
        self.buy_button.setToolTip('Opens the shop page in your browser.')
        self.buy_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(constants.BUY_URL)))
        self.buy_button.setVisible(not message)
        layout.addWidget(self.buy_button, 0, Qt.AlignmentFlag.AlignLeft)
        return box

    def _build_result(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 0, 0, 0)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.problems = QTreeWidget()
        self.problems.setHeaderLabels(['Photo', 'What is wrong'])
        self.problems.setColumnWidth(0, 210)
        self.problems.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.problems.setAlternatingRowColors(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)

        self.check_button = QPushButton('Check photos')
        self.check_button.clicked.connect(lambda: self.start(''))
        self.cancel_button = QPushButton('Cancel')
        self.cancel_button.clicked.connect(self.cancel)
        self.open_button = QPushButton('Open')
        self.open_button.clicked.connect(self._open_saved)
        self.folder_button = QPushButton('Show folder')
        self.folder_button.clicked.connect(self._open_folder)
        self.save_buttons = {}
        kinds = [('pdf', 'Save PDF...')]
        if self.pro_panel is not None:
            kinds += self.pro_panel.kinds()
        buttons = QHBoxLayout()
        buttons.addWidget(self.check_button)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        for kind, text in kinds:
            button = QPushButton(text)
            button.clicked.connect(lambda _=False, k=kind: self.start(k))
            self.save_buttons[kind] = button
            buttons.addWidget(button)
        for button in (self.check_button, self.cancel_button,
                       self.open_button, self.folder_button,
                       *self.save_buttons.values()):
            button.setAutoDefault(False)
        after = QHBoxLayout()
        after.addWidget(self.open_button)
        after.addWidget(self.folder_button)
        after.addStretch(1)

        layout.addWidget(self.summary)
        layout.addLayout(after)
        layout.addWidget(self.problems, 1)
        layout.addWidget(self.progress)
        layout.addLayout(buttons)
        self.summary.setText(
            'Press Check photos to see missing, unreadable and HEIC photos '
            'and photos without a position before you save.')
        return panel

    @staticmethod
    def _grow(layout):
        layout.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

    # ------------------------------------------------------------ state

    def _mode_changed(self, *_args):
        layer_mode = self.from_layer.isChecked()
        for widget in self.layer_rows:
            self._show_row(self.source_form, widget, layer_mode)
        for widget in self.folder_rows:
            self._show_row(self.source_form, widget, not layer_mode)
        self._show_row(self.report_form, self.caption_field, layer_mode)
        self._show_row(self.report_form, self.caption_box, not layer_mode)
        self.order_box.setItemText(
            0, 'As in the layer' if layer_mode else 'File name')
        self.order_box.model().item(2).setEnabled(layer_mode)
        if not layer_mode and self.order_box.currentIndex() == 2:
            self.order_box.setCurrentIndex(0)
        self._show_row(self.report_form, self.order_field,
                       self.order_box.currentData() == ph.ORDER_VALUE)
        if self.pro_panel is not None:
            self.pro_panel.set_source(
                self.layer_box.currentLayer() if layer_mode else None)

    @staticmethod
    def _show_row(form, widget, visible):
        """QFormLayout.setRowVisible is new in Qt 6.4."""
        widget.setVisible(visible)
        label = form.labelForField(widget)
        if label is not None:
            label.setVisible(visible)

    def _layer_changed(self, layer):
        for widget in (self.photo_field, self.caption_field,
                       self.order_field):
            widget.setLayer(layer)
        if layer is not None:
            name = self.guess_photo_field(layer)
            if name:
                self.photo_field.setField(name)
        self._mode_changed()

    @staticmethod
    def guess_photo_field(layer):
        fields = layer.fields()
        for index, field in enumerate(fields):
            if layer.editorWidgetSetup(index).type() == 'ExternalResource':
                return field.name()
        for pattern in (r'photo|foto|picture|image|bild',
                        r'path|file|attach|media'):
            for field in fields:
                if re.search(pattern, field.name(), re.IGNORECASE):
                    return field.name()
        return ''

    def _set_busy(self, busy, text=''):
        self.form.setEnabled(not busy)
        self.check_button.setEnabled(not busy)
        for button in self.save_buttons.values():
            button.setEnabled(not busy)
        self.cancel_button.setVisible(busy)
        self.cancel_button.setEnabled(busy)
        self.progress.setVisible(busy)
        if busy:
            self.progress.setValue(0)
        for button in (self.open_button, self.folder_button):
            button.setVisible(not busy and bool(self.saved_files))
        if text:
            self.summary.setText(text)

    def set_progress(self, share):
        self.progress.setValue(int(share * 100))

    def options(self):
        return ph.ReportOptions(
            title=self.title_edit.text().strip() or 'Photo report',
            page=self.page_box.currentText(),
            dpi=self.quality_box.currentData(),
            coordinates=self.coordinates_box.currentData(),
            order_by=self.order_box.currentData(),
            placeholders=self.placeholders.isChecked())

    # ------------------------------------------------------------ check

    def _collect(self):
        """Returns a function that lists the photos, for the background."""
        if self.from_folder.isChecked():
            folder = self.photo_folder.filePath().strip()
            if not os.path.isdir(folder):
                raise ReportError('Choose a folder with photos first.')
            deep = self.subfolders.isChecked()
            return lambda cancelled: ph.photos_from_folder(
                folder, deep, cancelled)
        layer = self.layer_box.currentLayer()
        if layer is None:
            raise ReportError('Choose a point layer first.')
        if not self.photo_field.currentField():
            raise ReportError('Choose the field with the photo path first.')
        if self.selected_only.isChecked() and not layer.selectedFeatureCount():
            raise ReportError('No points are selected in this layer.')
        source = ph.LayerSource(
            layer=layer,
            photo_field=self.photo_field.currentField(),
            base_folder=self.base_folder.filePath().strip(),
            caption=self.caption_field.expression(),
            selected_only=self.selected_only.isChecked())
        if self.order_box.currentData() == ph.ORDER_VALUE:
            source.order = self.order_field.expression()
        if self.pro_panel is not None:
            source.group = self.pro_panel.group_expression()
        found = ph.photos_from_layer(source)
        return lambda cancelled: found

    def start(self, kind):
        """Check the photos, then save when a kind of file is given."""
        if self.job is not None:
            return
        self.saved_files = []
        try:
            collect = self._collect()
        except (ReportError, ph.ExpressionProblem) as error:
            self._set_busy(False, str(error))
            return
        caption_from = ''
        if self.from_folder.isChecked():
            caption_from = self.caption_box.currentData()
        cache = self.cache

        def work(progress, cancelled):
            return ph.check_photos(collect(cancelled), progress, cancelled,
                                   caption_from, cache)

        self._run(WorkTask('Check photos', work,
                           lambda task: self._checked(task, kind)),
                  'Checking photos...')

    def _run(self, task, text):
        self.job = task
        self._set_busy(True, text)
        task.progressChanged.connect(
            lambda value: self.set_progress(value / 100))
        QgsApplication.taskManager().addTask(task)

    def _checked(self, task, kind):
        self.job = None
        if task.error is not None:
            self._set_busy(False, 'The check failed: {}'.format(task.error))
            return
        if task.isCanceled():
            self._set_busy(False, 'Cancelled.')
            return
        self.photos = task.result
        groups = ph.problem_list(self.photos)
        self._show_problems(groups)
        usable = sum(p.usable for p in self.photos)
        text = self._check_text(usable, groups)
        self._set_busy(False, text)
        if not kind:
            self.seen_problems = self._problem_key(groups)
            return
        if not self.photos or (
                not usable and not self.placeholders.isChecked()):
            return
        if groups and self._problem_key(groups) != self.seen_problems:
            self.seen_problems = self._problem_key(groups)
            self.summary.setText(
                text + ' Look at the list, then press the save button '
                'again to go on.')
            return
        self._save(kind)

    @staticmethod
    def _problem_key(groups):
        return [(title, [p.label for p in found]) for title, found in groups]

    def _check_text(self, usable, groups):
        if not self.photos:
            if self.from_folder.isChecked():
                return ('No JPG photos in this folder. Turn on Include '
                        'subfolders if they are deeper.')
            return 'The layer has no points to report.'
        text = '{} of {} photos can be used.'.format(
            usable, len(self.photos))
        bad = len(self.photos) - usable
        unplaced = sum(p.usable and p.position is None for p in self.photos)
        if bad:
            text += (' {} will show as an empty box.'
                     if self.placeholders.isChecked()
                     else ' {} will be left out.').format(bad)
        if unplaced:
            text += ' {} without a position will be kept.'.format(unplaced)
        if not groups:
            text += ' No problems found.'
        return text

    def _show_problems(self, groups):
        self.problems.clear()
        for title, found in groups:
            parent = QTreeWidgetItem(
                ['{} ({})'.format(title, len(found)), ''])
            self.problems.addTopLevelItem(parent)
            for photo in found:
                note = photo.problem or (
                    'Neither the map point nor the photo has a position.'
                    if self.from_layer.isChecked()
                    else 'The photo has no GPS position.')
                item = QTreeWidgetItem([photo.label, note])
                item.setToolTip(0, photo.label)
                item.setToolTip(1, note)
                parent.addChild(item)
            parent.setExpanded(True)
            parent.setFirstColumnSpanned(True)

    # ------------------------------------------------------------- save

    def ask_path(self, kind, title):
        """Ask where to save. Returns '' when the user stops."""
        settings = QgsSettings()
        folder = settings.value(constants.PLUGIN_ID + '/folder', '', type=str)
        if not os.path.isdir(folder):
            folder = QgsProject.instance().homePath() or os.path.expanduser(
                '~')
        name = file_name(title) + '.' + kind
        filters = {'pdf': 'PDF (*.pdf)', 'docx': 'Word (*.docx)'}
        path, _filter = QFileDialog.getSaveFileName(
            self, 'Save the report', os.path.join(folder, name),
            filters.get(kind, ''))
        if not path:
            return ''
        if not path.lower().endswith('.' + kind):
            path += '.' + kind
            if os.path.exists(path) and not self.confirm_replace([path]):
                return ''
        settings.setValue(constants.PLUGIN_ID + '/folder',
                          os.path.dirname(path))
        return path

    def confirm_replace(self, paths):
        names = '\n'.join(os.path.basename(p) for p in paths[:8])
        if len(paths) > 8:
            names += '\nand {} more'.format(len(paths) - 8)
        answer = QMessageBox.question(
            self, constants.PLUGIN_NAME,
            'These files are already there. Replace them?\n\n' + names)
        return answer == QMessageBox.StandardButton.Yes

    def _save(self, kind):
        options = self.options()
        path = self.ask_path(kind, options.title)
        if not path:
            return
        if self.pro_panel is not None:
            job = self.pro_panel.start_export(
                kind, self.photos, options, path, self)
            if job is not None:
                self.job = job
                self._set_busy(True, 'Making the report...')
            return
        report = PdfReport(ph.report_photos(self.photos, options), options)
        self._run(
            WorkTask('Save photo report',
                     lambda progress, cancelled: report.write(
                         path, progress, cancelled),
                     lambda task: self._saved(task, [path])),
            'Making the report...')

    def _saved(self, task, files):
        if isinstance(task.error, Cancelled) or (
                task.isCanceled() and task.error is None):
            self.export_ended([], [], 'Cancelled. No file was saved.')
        elif task.error is not None:
            self.export_ended([], [], 'The report was not saved. {}'.format(
                task.error))
        else:
            self.export_ended(files, task.result, '')

    def export_ended(self, files, notes, message):
        """Show the outcome. Also called by the add-on."""
        self.job = None
        self.saved_files = list(files)
        if files:
            if len(files) == 1:
                saved = 'Saved {}.'.format(files[0])
            else:
                saved = 'Saved {} reports in {}.'.format(
                    len(files), os.path.dirname(files[0]))
            message = ' '.join(t for t in (saved, message) if t)
        if notes:
            message += '\n' + '\n'.join(notes[:10])
            if len(notes) > 10:
                message += '\nand {} more notes.'.format(len(notes) - 10)
        self._set_busy(False, message)

    def cancel(self):
        if self.job is not None:
            self.cancel_button.setEnabled(False)
            self.summary.setText('Stopping...')
            self.job.cancel()

    def _open_saved(self):
        if self.saved_files:
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(self.saved_files[0]))

    def _open_folder(self):
        if self.saved_files:
            QDesktopServices.openUrl(QUrl.fromLocalFile(
                os.path.dirname(self.saved_files[0])))

    # ------------------------------------------------------------ close

    def shut_down(self):
        """Stop work before the window is destroyed."""
        if self.job is not None:
            self.job.forget()
            self.job = None
            self._set_busy(False, 'Cancelled.')

    def reject(self):
        self.close()

    def closeEvent(self, event):  # noqa: N802 (name set by Qt)
        self.shut_down()
        super().closeEvent(event)
