# loading_spinner.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""An Adw.Spinner with Gtk.Spinner's start()/stop() calls.

Gtk.Spinner renders nothing inside the app window, so loading indicators
use Adw.Spinner, which always animates while shown. A stopped Gtk.Spinner
drew nothing either, so start() and stop() here show and hide the spinner:
existing call sites keep working unchanged. Adw.Spinner is a final type,
so the methods are attached to the instance instead of a subclass.
"""

import gi

gi.require_version("Adw", "1")
from gi.repository import Adw


def LoadingSpinner(spinning=False, **kwargs):
    spinner = Adw.Spinner(**kwargs)
    spinner.set_visible(bool(spinning))
    spinner.start = lambda: spinner.set_visible(True)
    spinner.stop = lambda: spinner.set_visible(False)
    spinner.get_spinning = spinner.get_visible
    spinner.set_spinning = lambda on: spinner.set_visible(bool(on))
    return spinner
