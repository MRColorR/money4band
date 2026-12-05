import os
import unittest

from money4band.core.loader import load_app_config_with_overlays


class TestAppConfigCommands(unittest.TestCase):
    def test_sensitive_commands_are_exec_form_lists(self):
        app_config_path = os.path.join("config", "m4b-config.json")
        app_config = load_app_config_with_overlays(app_config_path)
        from money4band.core.loader import get_category_entries

        apps_by_name = {
            app["name"]: app for app in get_category_entries(app_config, "supported")
        }

        honeygain_cmd = apps_by_name["HONEYGAIN"]["compose_config"].get("command")
        self.assertNotIn("IPROYALPAWNS", apps_by_name)
        pawns = next(
            app
            for app in get_category_entries(app_config, "deprecated")
            if app["name"] == "IPROYALPAWNS"
        )
        self.assertEqual(pawns["app_details"]["status"], "retired")
        iproyal_cmd = pawns["compose_config"]["command"]
        traff_cmd = apps_by_name["TRAFFMONETIZER"]["compose_config"].get("command")

        self.assertIsInstance(honeygain_cmd, list)
        self.assertIsInstance(iproyal_cmd, list)
        self.assertIsInstance(traff_cmd, list)

        self.assertIn("${HONEYGAIN_PASSWORD}", honeygain_cmd)
        self.assertIn("-password=${IPROYALPAWNS_PASSWORD}", iproyal_cmd)
        self.assertIn("${TRAFFMONETIZER_TOKEN}", traff_cmd)


if __name__ == "__main__":
    unittest.main()
