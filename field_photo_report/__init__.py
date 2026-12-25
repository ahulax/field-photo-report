# SPDX-License-Identifier: GPL-2.0-or-later
"""Field Photo Report: numbered PDF photo logs from geotagged site photos."""


def classFactory(iface):  # noqa: N802 (name set by QGIS)
    from .plugin import FieldPhotoReportPlugin
    return FieldPhotoReportPlugin(iface)
