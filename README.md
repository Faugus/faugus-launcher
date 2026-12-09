# Faugus
A lightweight and minimalist game launcher

### Support the project
<a href='https://ko-fi.com/K3K210EMDU' target='_blank'><img src="https://img.shields.io/badge/Ko--fi-Buy%20me%20a%20coffee-29ABE0?logo=kofi&logoColor=white&style=for-the-badge" height="35"/></a>&nbsp;&nbsp;
<a href='https://www.paypal.com/donate/?business=57PP9DVD3VWAN&no_recurring=0&currency_code=USD' target='_blank'><img src="https://img.shields.io/badge/PayPal-Donate-003087?logo=paypal&logoColor=white&style=for-the-badge" height="35"/></a>

### Join the community
<a href='https://discord.gg/WMYtXdkDy9' target='_blank'><img src="https://img.shields.io/badge/Discord-Join%20the%20server-5865F2?logo=discord&logoColor=white&style=for-the-badge" height="35"/></a>

# Installation
## Arch-based distributions (AUR)
```
yay -S --noconfirm faugus-launcher
```

## Fedora / Nobara (Copr)
```
sudo dnf -y copr enable faugus/faugus-launcher
sudo dnf -y install faugus-launcher
```

## Debian-based distributions
### PPA (Ubuntu, Mint, KDE Neon...)
```
sudo dpkg --add-architecture i386
sudo add-apt-repository -y ppa:faugus/faugus-launcher
sudo apt update
sudo apt install -y faugus-launcher
```
### .deb package
```
sudo dpkg --add-architecture i386
sudo apt update
sudo apt install -y wget
mkdir -p ~/faugus-launcher
wget -P ~/faugus-launcher https://github.com/Faugus/faugus-launcher/releases/download/2.6.3/faugus-launcher_2.6.3-1_all.deb
sudo apt install -y ~/faugus-launcher/*.deb
sudo rm -r ~/faugus-launcher
```

## [Flatpak](https://flathub.org/apps/io.github.Faugus.faugus-launcher)
### Installation:
```
flatpak install flathub io.github.Faugus.faugus-launcher
```
### Running:
```
flatpak run io.github.Faugus.faugus-launcher
```
### MangoHud installation:
```
flatpak install org.freedesktop.Platform.VulkanLayer.MangoHud/x86_64/26.08
```
### Important permissions:
```
# Allow Faugus Launcher to detect Steam users and games
sudo flatpak override io.github.Faugus.faugus-launcher --filesystem=~/.var/app/com.valvesoftware.Steam/
sudo flatpak override io.github.Faugus.faugus-launcher --talk-name=org.freedesktop.Flatpak

# Allow Steam to run Faugus Launcher shortcuts
sudo flatpak override com.valvesoftware.Steam --talk-name=org.freedesktop.Flatpak

# Allow Steam to see Faugus Launcher games icons
sudo flatpak override com.valvesoftware.Steam --filesystem=~/.var/app/io.github.Faugus.faugus-launcher/config/faugus-launcher/
sudo flatpak override com.valvesoftware.Steam --filesystem=~/.config/faugus-launcher/
```

## Build from source
```
meson setup builddir --prefix=/usr
cd builddir
ninja
sudo ninja install
```
### Dependencies:
```
meson ninja pygobject requests pillow vdf psutil icoextract gtk4 libadwaita libmanette webkitgtk-6.0
```

# Usage
[![YouTube](http://i.ytimg.com/vi/Ay6C2f55Pc8/hqdefault.jpg)](https://www.youtube.com/watch?v=Ay6C2f55Pc8)

# Information
### Default prefixes location
```
~/Faugus/
```

### Protons location
```
~/.local/share/Steam/compatibilitytools.d/
```

### Themes location
Native and Flatpak.
```
~/.themes
```
Native. Flatpak needs permission.
```
~/.local/share/themes
```
```
sudo flatpak override io.github.Faugus.faugus-launcher --filesystem=xdg-data/themes:ro
```

Native only.
```
/usr/share/themes
```

### GitHub API limit
The Proton Manager and the "Latest" runners look up releases through the GitHub API, which allows 60 requests an hour without a token. Set `GITHUB_TOKEN` in the environment Faugus starts with (not in Global Environment Variables) to a GitHub access token to raise this to 5,000 an hour. A fine-grained token with no permissions is enough.

### Gamepad mapping
| Action        | Playstation | Xbox     |
|---------------|-------------|----------|
| Confirm       | Cross       | A        |
| Cancel        | Circle      | B        |
| Game menu     | Triangle    | Y        |
| Kill          | Square      | X        |
| Add game/app  | L1          | LB       |
| Settings      | R1          | RB       |
| Power options | Options     | Menu     |

# Translations
[![Translation status](https://hosted.weblate.org/widget/faugus-launcher/faugus-launcher/svg-badge.svg)](https://hosted.weblate.org/engage/faugus-launcher/)

Translations are managed on [Weblate](https://hosted.weblate.org/projects/faugus-launcher/faugus-launcher/) — Sign in, pick your language, and translate directly in the browser.

# Screenshots

<details>
<summary><b>Main window</b></summary>
<br>

**List**
<br><img src="screenshots/main-list.png">

**Grid**
<br><img src="screenshots/main-grid.png">

**Covers**
<br><img src="screenshots/main-covers.png">

**Carrousel**
<br><img src="screenshots/main-carrousel.png">

</details>

<details>
<summary><b>Add/Edit game</b></summary>
<br>
<img src="screenshots/add-main.png">&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;<img src="screenshots/add-tool.png">
</details>

<details>
<summary><b>Settings</b></summary>
<br>
<img src="screenshots/settings-general.png">
<br>
<img src="screenshots/settings-interface.png">
</details>

<details>
<summary><b>Proton Manager</b></summary>
<br>
<img src="screenshots/proton-manager.png">
</details>
