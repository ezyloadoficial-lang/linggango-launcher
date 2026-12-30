# Linggango 6.6.9 — Launcher (Minecraft 1.20.1 · Forge 47.4.20)

![Minecraft](https://img.shields.io/badge/Minecraft-1.20.1-22c55e?style=flat-square)
![Forge](https://img.shields.io/badge/Forge-47.4.20-f59e0b?style=flat-square)
![Launcher](https://img.shields.io/badge/Launcher-v1.1.0-3b82f6?style=flat-square)

Launcher visual open source para **Linggango 6.6.9** (modpack RPG estilo *Terraria*): compatible con cuentas **Premium (Microsoft)** y **No Premium**, con instalación automática de **Java 17**, **Forge `1.20.1-47.4.20`**, instancia aislada y cambio en 1 clic entre **`LITE`** y **`COMPLETO`**.

---

## Descargar **`Linggango.exe`**

1. Descarga **`Linggango.exe`** (~25 MB) desde el [Release **`launcher-v1.1`**](https://github.com/ezyloadoficial-lang/linggango-launcher/releases/tag/launcher-v1.1).
2. Ábrelo y elige tu cuenta:
   - **No Premium:** escribe tu nickname.
   - **Premium (Microsoft):** inicia sesión con tu cuenta oficial de Microsoft (OAuth2; se guarda **solo en tu PC**).
3. Deja **`LITE`** *(Recomendado)* o cambia a **`COMPLETO`** *(+52 MB: shaders, animaciones y cinemáticas)* y ajusta la **RAM**.
4. Pulsa **`▶ JUGAR`**: el launcher descarga todo automáticamente, crea una instancia aislada en **`%APPDATA%\Linggango\`** y abre directo en la **Lista de Servidores** para que pegues la IP del servidor.

---

## `LITE` vs `COMPLETO`

| Característica | `LITE` *(Recomendado)* | `COMPLETO` *(+52 MB)* |
|---|---|---|
| Mods y compatibilidad multijugador | **421 mods** | **434 mods** |
| Horizonte lejano (`Sprez's Far View`, tecla **`F7`**) | Preset **`POTATO`** | Preset **`LOW`** |
| Optimizaciones (`Embeddium`, `ModernFix`, `FerriteCore`, `EntityCulling`, `Alternate Current`, `FastSuite/Workbench/Furnace`, `Clumps`, `Saturn`) | Incluidas | Incluidas |
| Shaders (`Mellow v3.5`, `Spudlight V2`, `Bliss v2.1.2`, `Complementary`, `Solas`) | No | Incluidos (`Mellow v3.5` activo) |
| Animaciones estilo *Actions & Stuff* (`Punchy!`, `Punchy! Moves`, `Fresh Animations`, `Fluid & Foolish`, `HyperPunchy`) | No | Incluidas |
| Extras (`Better Third Person` **`F5`**, `Cinematic Interactions`, `Absolute Afk Cinema`, `Show the Lyrics` **`B`**) | No | Incluidos |

> Puedes cambiar entre `LITE` y `COMPLETO` en cualquier momento sin volver a descargar los `1.9 GB` base.

---

## Privacidad y Seguridad

- No se almacena ninguna contraseña ni token en este repositorio.
- Las sesiones de Microsoft se guardan únicamente de forma local en **`%APPDATA%\Linggango\ms_account.json`**.
- No modifica `.minecraft`, SKlauncher, CurseForge ni otros launchers.
- Código fuente completo: [`launcher/src/linggango_launcher.py`](launcher/src/linggango_launcher.py).
