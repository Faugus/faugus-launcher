<div align="center">
  <img src="assets/faugus-launcher.svg" width="96" alt="">
  <h1>Faugus</h1>
  <p>A lightweight and minimalist game launcher</p>

  <a href="https://discord.gg/WMYtXdkDy9"><img src="https://img.shields.io/badge/Discord-145374?style=for-the-badge&logo=discord&logoColor=white" height="30" alt="Discord"></a>
  <a href="https://ko-fi.com/K3K210EMDU"><img src="https://img.shields.io/badge/Ko--fi-145374?style=for-the-badge&logo=kofi&logoColor=white" height="30" alt="Ko-fi"></a>
  <a href="https://www.paypal.com/donate/?business=57PP9DVD3VWAN&no_recurring=0&currency_code=USD"><img src="https://img.shields.io/badge/PayPal-145374?style=for-the-badge&logo=paypal&logoColor=white" height="30" alt="PayPal"></a>

  <br><br>
  <img src="screenshots/main-showcase.png" alt="Showcase">
</div>

## Installation

<details>
<summary><b>Arch (AUR)</b></summary>

```
yay -S --noconfirm faugus-launcher
```

</details>

<details>
<summary><b>Fedora / Nobara (Copr)</b></summary>

```
sudo dnf -y copr enable faugus/faugus-launcher
sudo dnf -y install faugus-launcher
```

</details>

<details>
<summary><b>Ubuntu / Mint / Pop!_OS / Zorin (PPA)</b></summary>

```
sudo dpkg --add-architecture i386
sudo add-apt-repository -y ppa:faugus/faugus-launcher
sudo apt update
sudo apt install -y faugus-launcher
```

</details>

<details>
<summary><b>Debian (.deb)</b></summary>

```
sudo dpkg --add-architecture i386
sudo apt update
sudo apt install -y wget
mkdir -p ~/faugus-launcher
wget -P ~/faugus-launcher https://github.com/Faugus/faugus-launcher/releases/download/2.7.2/faugus-launcher_2.7.2-1_all.deb
sudo apt install -y ~/faugus-launcher/*.deb
sudo rm -r ~/faugus-launcher
```

</details>

<details>
<summary><b>NixOS / Nix (nixpkgs)</b></summary>

Available in [nixpkgs](https://search.nixos.org/packages?channel=unstable&show=faugus-launcher&query=faugus-launcher). It is maintained by the nixpkgs community, so please report packaging issues [there](https://github.com/NixOS/nixpkgs/issues).

NixOS (`configuration.nix`):
```nix
environment.systemPackages = [ pkgs.faugus-launcher ];
```

Try it without installing:
```
nix-shell -p faugus-launcher --run faugus-launcher
```

</details>

<details>
<summary><b>Flatpak</b></summary>

Available on [Flathub](https://flathub.org/apps/io.github.Faugus.faugus-launcher).

```
flatpak install flathub io.github.Faugus.faugus-launcher
flatpak run io.github.Faugus.faugus-launcher
```

</details>

<details>
<summary><b>Build from source</b></summary>

Dependencies:
```
meson ninja pygobject requests pillow vdf psutil icoextract gtk4 libadwaita libmanette webkitgtk-6.0
```

Build:
```
meson setup builddir --prefix=/usr
cd builddir
ninja
sudo ninja install
```

</details>

## Usage

[Watch the video guide](https://www.youtube.com/watch?v=Ay6C2f55Pc8)

<details>
<summary><b>Gamepad</b></summary>

| Action        | Playstation | Xbox     |
|---------------|-------------|----------|
| Confirm       | Cross       | A        |
| Cancel        | Circle      | B        |
| Game menu     | Triangle    | Y        |
| Kill          | Square      | X        |
| Add game/app  | L1          | LB       |
| Settings      | R1          | RB       |
| Power options | Options     | Menu     |

</details>

<details>
<summary><b>File locations</b></summary>

| | |
|---|---|
| Prefixes | `~/Faugus/` |
| Protons | `~/.local/share/Steam/compatibilitytools.d/` |
| Themes | `~/.themes` |
| Themes (Flatpak needs permission) | `~/.local/share/themes` |
| Themes (native only) | `/usr/share/themes` |

Flatpak permission for `~/.local/share/themes`:
```
sudo flatpak override io.github.Faugus.faugus-launcher --filesystem=xdg-data/themes:ro
```

</details>

<details>
<summary><b>GitHub API limit</b></summary>

The Proton Manager and the "Latest" runners look up releases through the GitHub API, which allows 60 requests an hour without a token.<br>
Set `GITHUB_TOKEN` in the environment Faugus starts with (not in Global Environment Variables) to a GitHub access token to raise this to 5,000 an hour.<br>
A fine-grained token with no permissions is enough.

</details>

## Screenshots

<table>
  <tr>
    <th>List</th>
    <th>Grid</th>
    <th>Covers</th>
  </tr>
  <tr>
    <td align="center"><img src="screenshots/main-list.png" height="180" alt="List"></td>
    <td align="center"><img src="screenshots/main-grid.png" height="180" alt="Grid"></td>
    <td align="center"><img src="screenshots/main-covers.png" height="180" alt="Covers"></td>
  </tr>
</table>

## Translations

Help translate Faugus on [Weblate](https://hosted.weblate.org/engage/faugus-launcher/).
