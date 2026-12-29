import unittest

from faugus import runner


class SplashStatusTests(unittest.TestCase):
    def test_custom_proton_label_is_recognized(self):
        labels = ["Anime-Proton Latest"]
        self.assertEqual(runner.status_component("Downloading Anime-Proton Latest...", labels),
                         "Anime-Proton Latest")
        self.assertEqual(runner.status_component("Updating Anime-Proton Latest...", labels),
                         "Anime-Proton Latest")
        self.assertEqual(runner.status_component("Anime-Proton Latest is up to date.", labels),
                         "Anime-Proton Latest")
        self.assertIsNone(runner.status_component("Something else is up to date.", labels))

    def test_builtin_components_still_recognized(self):
        self.assertEqual(runner.status_component("BattlEye and Easy Anti-Cheat are up to date."),
                         "BattlEye and Easy Anti-Cheat")
        self.assertEqual(runner.status_component("Proton-CachyOS is up to date."), "Proton-CachyOS")


if __name__ == "__main__":
    unittest.main()
