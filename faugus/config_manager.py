from faugus.language_config import *
from faugus.core import load_json_file, save_json_file


class ConfigManager:
    def __init__(self):
        self.default_config = {
            'auto-close-on-launch': 'False',
            'default-prefix': PREFIXES_DIR,
            'mangohud': 'False',
            'gamemode': 'False',
            'discord-rpc-enabled': 'False',
            'sdl-enabled': 'False',
            'no-sleep-enabled': 'False',
            'default-runner': 'Proton-CachyOS Latest',
            'lossless-location': '',
            'gpu': '',
            'splash-window-enabled': 'True',
            'system-tray': 'False',
            'autostart-enabled': 'False',
            'mono-icon': 'False',
            'interface-mode': 'List',
            'labels-enabled': 'False',
            'zoom-enabled': 'False',
            'auto-create-shortcuts': 'False',
            'steam-prefix': 'False',
            'wayland-driver': 'False',
            'wow64-enabled': 'False',
            'language': lang,
            'show-hidden': 'False',
            'automatic-updates': 'True',
            'show-donate': 'True',
            'donate-last': '',
            'playtime': 0,
            'gamepad-navigation': 'False',
            'minimized-startup-enabled': 'False',
            'categories-enabled': 'False',
            'auto-hide-enabled': 'False',
            'sort-enabled': 'False',
            'header-bar': 'False',
            'backup-auto-enabled': 'False',
            'backup-frequency': 'daily',
            'backup-target-day': '0',
            'backup-dest-dir': '',
            'backup-last-date': '',
            'startup-window-size': 'None',
            'interface-theme': 'system',
            'accent-mode': 'system',
            'accent-color': 'rgb(61,174,233)',
            'theme-engine': 'adwaita',
            'steamgriddb-api-key': '',
            'steamgriddb-enabled': 'False',
            'background-mode': 'default',
            'overview-color-mode': 'default',
            'widget-color-mode': 'default',
            'background-color': 'rgb(61,174,233)',
            'overview-color': 'rgb(61,174,233)',
            'banner-enabled': 'True',
            'grid-position': 'Middle',
            'grid-orientation': 'Vertical',
            'grid-max-children-enabled': 'False',
            'grid-max-children-per-line': '20',
            'overview-enabled': 'False',
            'width': '1280',
            'height': '720',
            'cover-size': '100',
            'sort': 'alpha',
            'category': 'all',
            'steam-user': 'all',
            'interface-sounds-enabled': 'False',
            'interface-sounds-theme': 'cloud',
            'interface-sounds-volume': '50',
            'interface-sounds-custom-navigate': '',
            'interface-sounds-custom-confirm': '',
            'interface-sounds-custom-cancel': '',
            'interface-sounds-custom-warning': '',
        }

        self.config = {}
        self.load_config()

    def load_config(self):
        self.config = load_json_file(CONFIG_FILE_DIR, default={})

        updated = False
        for key, default_value in self.default_config.items():
            if key not in self.config:
                self.config[key] = default_value
                updated = True

        if updated or not os.path.isfile(CONFIG_FILE_DIR):
            self.save_config()

    def save_config(self):
        save_json_file(self.config, CONFIG_FILE_DIR)

    def get_accent_color(self):
        if self.config.get('accent-mode') == 'custom':
            return self.config.get('accent-color')
        return 'system'

    def set_value(self, key, value):
        if key not in self.default_config:
            return

        self.config[key] = str(value)
