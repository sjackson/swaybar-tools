"""Brightness routing tests. No Wayland session or hardware writes needed."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import brightness
import popupctl


class BrightnessTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDG_RUNTIME_DIR=directory))
        self.state = Path(directory) / "display-state"
        self.enterContext(patch.object(brightness, "STATE", self.state))
        self.gamma = self.enterContext(patch.object(brightness, "ensure_gammad"))
        self.run_cmd = self.enterContext(patch.object(brightness.subprocess, "run"))

    def test_explicit_target_beats_focus_and_never_falls_back_when_disconnected(self):
        self.run_cmd.return_value.stdout = json.dumps([
            {"name": "eDP-1", "active": True, "focused": True},
            {"name": "HDMI-A-1", "active": True, "focused": False},
            {"name": "DP-1", "active": False},
        ])
        self.assertEqual(brightness.active_output()["name"], "eDP-1")
        self.assertEqual(brightness.active_output("HDMI-A-1")["name"], "HDMI-A-1")
        self.assertIsNone(brightness.active_output("DP-1"))

    def test_external_wheel_slider_and_preset_are_independent(self):
        self.state.write_text("auto=1\ndim=0.85\n")
        brightness.adjust("HDMI-A-1", step=-5)
        self.assertEqual(brightness.percent("HDMI-A-1"), 95)
        brightness.adjust("HDMI-A-1", value=71)
        brightness.adjust("DP-1", step=-5)
        brightness.update_state(lambda _: {"dim": 1})
        self.assertEqual(brightness.state_values(),
                         {"auto": 1, "dim": 1, "brightness.HDMI-A-1": 71, "brightness.DP-1": 95})
        self.gamma.assert_called_with(reload=True)
        self.run_cmd.assert_not_called()

    def test_wheel_limits(self):
        brightness.adjust("HDMI-A-1", step=-120)
        self.assertEqual(brightness.percent("HDMI-A-1"), 10)
        brightness.adjust("HDMI-A-1", step=120)
        self.assertEqual(brightness.percent("HDMI-A-1"), 100)

    def test_internal_panel_only_uses_backlight(self):
        with patch.object(brightness, "percent", return_value=3):
            brightness.adjust("eDP-1", step=-5)
        self.assertEqual(self.run_cmd.call_args.args[0][-1], "1%")
        brightness.adjust("eDP-1", value=45)
        self.assertEqual(self.run_cmd.call_args.args[0],
                         ["brightnessctl", "-q", "-c", "backlight", "set", "45%"])
        self.gamma.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_each_click_passes_its_own_output_to_the_shared_daemon(self):
        with patch.object(popupctl, "send") as send:
            for output in ("HDMI-A-1", "eDP-1"):
                with patch.dict(os.environ, SWAYBAR_OUTPUT=output):
                    popupctl.main(["toggle", "display-popup"])
                    self.assertEqual(send.call_args.args[1], ["toggle", "display-popup", output])
                    popupctl.main(["toggle", "clock-popup"])
                    self.assertEqual(send.call_args.args[1], ["toggle", "clock-popup"])


if __name__ == "__main__":
    unittest.main()
