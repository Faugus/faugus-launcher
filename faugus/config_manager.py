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
            'cloud-saves': 'True',
            'dlcs': 'True',
            'game-update-check': 'True',
            'game-auto-update': 'False',
            'game-update-launch': 'True',
            'default-runner': 'Proton-CachyOS Latest',
            'default-runtime': 'umu-steamrt4',
            'lossless-location': '',
            'gpu': '',
            'splash-window-enabled': 'True',
            'system-tray': 'False',
            'autostart-enabled': 'False',
            'mono-icon': 'False',
            'interface-mode': 'List',
            'labels-enabled': 'False',
            'platform-icons-enabled': 'False',
            'auto-create-shortcuts': 'False',
            'wayland': 'False',
            'wow64': 'False',
            'optiscaler': 'False',
            'language': lang,
            'show-hidden': 'False',
            'automatic-updates': 'True',
            'show-donate': 'True',
            'donate-last': '',
            'whats-new-version': '',
            'whats-new-enabled': 'True',
            'appimage-update-check': 'True',
            'playtime': 0,
            'gamepad-navigation': 'False',
            'minimized-startup-enabled': 'False',
            'categories-enabled': 'False',
            'auto-hide-enabled': 'False',
            'search-enabled': 'True',
            'kill-enabled': 'True',
            'clock-enabled': 'True',
            'clock-format': '',
            'sort-enabled': 'False',
            'header-bar': 'False',
            'hide-title-bar': 'False',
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
            'overview-title-color-mode': 'default',
            'overview-title-color': 'rgb(255,255,255)',
            'overview-title-outline-mode': 'default',
            'overview-title-outline-color': 'rgb(255,255,255)',
            'overview-title-outline-opacity': 0,
            'overview-details-border-mode': 'default',
            'overview-details-border-color': 'rgb(255,255,255)',
            'overview-details-border-opacity': 0,
            'overview-background-mode': 'default',
            'widget-color-mode': 'default',
            'widget-color': 'rgb(61,174,233)',
            'background-color': 'rgb(61,174,233)',
            'overview-color': 'rgb(61,174,233)',
            'overview-background-color': 'rgb(61,174,233)',
            'background-opacity': 30,
            'widget-opacity': 100,
            'widget-text-color-mode': 'default',
            'widget-text-color': 'rgb(255,255,255)',
            'overview-background-opacity': 100,
            'banner-enabled': 'True',
            'grid-position': 'Middle',
            'grid-orientation': 'Vertical',
            'carousel-style': 'Fan',
            'top-bar-order': 'search,categories,add,clock,settings,sort,kill',
            'grid-max-children-enabled': 'False',
            'grid-max-children-per-line': '20',
            'overview-enabled': 'True',
            'width': '1280',
            'height': '720',
            'cover-size': '100',
            'overview-size': '100',
            'overview-position': 'Above',
            'sort': 'alpha',
            'category': 'all',
            'steam-user': 'all',
            'epic-library': '',
            'gog-library': '',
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
