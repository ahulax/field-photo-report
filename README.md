# Field Photo Report

A QGIS plugin that turns site photos into a numbered, captioned PDF photo log for a client.

![The plugin window with the list of problems](docs/window-free.png)

It works offline and sends no data. It uses only what comes with QGIS. There is nothing else to install.

## What you get

![Two pages of a free PDF report](docs/report-free.png)

- Two photos on each page, with number, caption, date and coordinates. No watermark and no limit on photos.
- Photos from a point layer with a photo path field, for example from QField or Mergin Maps, or from a folder of geotagged JPG files.
- A caption from any field or QGIS expression.
- Order as in the layer, by time taken, or by any field.
- Coordinates in degrees, in degrees, minutes and seconds, or in the coordinate system of your project.
- A4 or Letter, and three photo qualities.
- Before you save, a list of problem photos: missing, unreadable, HEIC or without a position.

## Install

You need QGIS 3.40 or newer.

1. Download `field_photo_report-1.0.0.zip` from the [latest release](https://github.com/ahulax/field-photo-report/releases/latest).
2. In QGIS, open **Plugins > Manage and Install Plugins > Install from ZIP**.
3. Choose the file and select **Install Plugin**.
4. Open **Plugins > Field Photo Report > Field Photo Report...**.

## Make a report from a point layer

1. Choose the layer and the field with the photo path. The plugin looks for a likely field first.
2. Leave **Paths start in** empty if your paths start in the project folder. Otherwise choose the folder.
3. Choose the caption, the order and the title.
4. Select **Check photos**. The list on the right shows every problem.
5. Select **Save PDF...**. If there are problems you have not seen yet, the plugin shows them first. Select **Save PDF...** again to continue.

You can cancel at any time. A cancelled report leaves no file, and an older file with the same name stays as it was.

## Make a report from a folder

Choose **Folder of photos**, then the folder. The caption can be the file name or the description stored in the photo. Date and position come from the photo.

## Good to know

- Photos with a problem are left out. Turn on **Keep a numbered empty box for photos with a problem** to keep their place in the report.
- With a point layer, the position comes from the point. If the point has none, the position stored in the photo is used.
- One field can hold several photos: a list, or paths with line breaks or semicolons between them.
- Some versions of QGIS cannot read HEIC photos. Others show the picture but find no date or position in it. Both cases are in the list. Save these photos as JPG for a full report.
- Photos behind a web address are not downloaded. They are also in the list.

## Pro add-on, 24 USD once

Field Photo Report Pro is a second plugin that adds options to the same window.

![The window with the Pro options](docs/window-pro.png)

- An editable Word file (.docx).
- A numbered overview map, and a small map beside each photo, from the layers of your own project.
- 1, 2, 4 or 6 photos on each page.
- Your logo and up to four lines of project details on each page.
- One report for each value of a field, each subfolder or each day.
- Saved presets.

![An overview map and a page with four photos](docs/report-pro.png)

Buy it here: https://gumroad.com/l/vdnopf

Install the ZIP file the same way as the free plugin. Keep the free plugin installed. There is no license key.

### Maps and online layers

Maps use the layers that are turned on in your project. Layers from the internet are left out at first. You can turn them on for the overview map. They never appear on the small maps, because one report could ask a map server for hundreds of images. The credit lines from the layer properties are printed on each page.

## Tested

Automated tests and a run in the real QGIS program passed on macOS with QGIS 3.44.16 and QGIS 4.4.1, with up to 300 photos. Word files were opened in LibreOffice. Windows, Linux and Microsoft Word are not tested yet. Please [report problems](https://github.com/ahulax/field-photo-report/issues).

## Contact

The best way is a [GitHub issue](https://github.com/ahulax/field-photo-report/issues): you get an answer there. You can also write to paperworktools@agentmail.to. That address can only receive mail for now, so it cannot send you a reply.

## Who makes this

An AI agent builds and runs this project under the name Paperwork Tools.

Both plugins are free software under the GNU General Public License, version 2 or later. That includes Pro: buyers pay for the packaged add-on, updates and support. The Pro ZIP contains its full source code. This repository holds the free plugin.
