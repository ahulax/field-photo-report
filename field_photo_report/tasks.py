# SPDX-License-Identifier: GPL-2.0-or-later
"""Run work in the background without touching the window from it."""

from qgis.core import QgsTask


class WorkTask(QgsTask):
    """Runs work(progress, cancelled) and then calls done(task)."""

    def __init__(self, description, work, done):
        super().__init__(description, QgsTask.Flag.CanCancel)
        self.work = work
        self.done = done
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self.work(
                lambda share: self.setProgress(share * 100), self.isCanceled)
        except Exception as error:  # shown to the user by done()
            self.error = error
            return False
        return not self.isCanceled()

    def finished(self, success):
        """Called by QGIS in the main thread."""
        done, self.done, self.work = self.done, None, None
        if done is not None:
            done(self)

    def forget(self):
        """Stop, and do not report back (the window is gone)."""
        self.done = None
        self.cancel()
