"""Paramètres modifiables depuis l'interface, et écriture du fichier TOML.

Seuls les paramètres déclarés ici sont modifiables. En sont exclus à dessein les
adresses (changer celle de l'Envoy enverrait le jeton ailleurs), le Shelly et
`dry_run`.
"""

from __future__ import annotations

import os
import tempfile
import threading
import tomllib
from dataclasses import dataclass
from pathlib import Path

import tomlkit

from domotic import config


class SettingsError(Exception):
    """Modification refusée ; le message est destiné à l'utilisateur."""


@dataclass(frozen=True)
class IntSetting:
    section: str
    key: str
    label: str
    unit: str
    low: int
    high: int
    help: str

    def parse(self, values: list[str]) -> int:
        try:
            n = int(values[0])
        except (IndexError, ValueError):
            raise SettingsError(f"{self.label} : nombre entier attendu.") from None
        if not self.low <= n <= self.high:
            raise SettingsError(f"{self.label} : entre {self.low} et {self.high} {self.unit}.")
        return n


@dataclass(frozen=True)
class PriceSetting:
    section: str
    key: str
    label: str
    unit: str = "cts €/kWh"
    low: float = 0.01
    high: float = 200
    help: str = "TTC"

    def parse(self, values: list[str]) -> float:
        try:
            price = float(values[0].replace(",", "."))
        except (IndexError, ValueError):
            raise SettingsError(f"{self.label} : prix attendu, par exemple 16,54.") from None
        if not self.low <= price <= self.high:
            raise SettingsError(f"{self.label} : entre {self.low} et {self.high} {self.unit}.")
        return price


@dataclass(frozen=True)
class MonthsSetting:
    section: str
    key: str
    label: str
    help: str

    def parse(self, values: list[str]) -> list[int]:
        try:
            months = {int(v) for v in values}
        except ValueError:
            raise SettingsError(f"{self.label} : mois invalide.") from None
        if not months <= set(range(1, 13)):
            raise SettingsError(f"{self.label} : mois invalide.")
        # Ordre de la saison Tempo (1er septembre - 31 août), comme dans le fichier d'exemple.
        return sorted(months, key=lambda m: (m - 9) % 12)


Setting = IntSetting | PriceSetting | MonthsSetting

ENLIGHTEN: tuple[Setting, ...] = (
    IntSetting("water_heater", "max_report_age_min", "Âge maximal d'une mesure", "min", 16, 60,
               "Au-delà, la production Enlighten est affichée comme périmée. Sans effet sur la chauffe. "
               "Les remontées arrivent environ toutes les 15 min."),
)
HEATER: tuple[Setting, ...] = (
    IntSetting("water_heater", "heating_target_min", "Temps de chauffe maximal par jour", "min", 30, 450,
               "360 min = 6 h. Appliqué en entier sans prévision, ou quand le thermostat n'a pas coupé la veille : "
               "prévoir de quoi chauffer tout le ballon. Sinon, c'est un plafond."),
    IntSetting("water_heater", "heating_margin_min", "Marge sur le temps de chauffe prévu", "min", 15, 450,
               "Temps visé = prévision + marge. Le soleil s'arrête à ce temps, les heures creuses complètent "
               "en fin de nuit. Avec 450 min, c'est toujours le maximum qui s'applique."),
)
TEMPO: tuple[Setting, ...] = (
    IntSetting("tempo", "retry_s", "Délai entre deux essais", "s", 60, 86400,
               "Tant que la couleur est inconnue."),
    MonthsSetting("water_heater", "unknown_tempo_is_red_months", "Mois prudents",
                  "Ces mois-ci, une couleur inconnue compte comme un jour rouge."),
)

PRICES: tuple[Setting, ...] = tuple(
    PriceSetting("prices", f"{color}_{period}", f"{color_label} {period_label}")
    for color, color_label in (("blue", "Bleu"), ("white", "Blanc"), ("red", "Rouge"))
    for period, period_label in (("offpeak", "heures creuses"), ("peak", "heures pleines"))
) + (PriceSetting("prices", "resale", "Rachat du surplus", low=0,
                  help="Prix payé pour le surplus injecté ; 0 s'il n'est pas vendu"),)

_write_lock = threading.Lock()


def current(text: str, setting: Setting):
    return tomllib.loads(text)[setting.section][setting.key]


def edited(text: str, changes: dict[Setting, object]) -> str:
    """Contenu modifié, commentaires et mise en forme conservés."""
    doc = tomlkit.parse(text)
    for setting, value in changes.items():
        if current(text, setting) != value:
            doc[setting.section][setting.key] = value
    return tomlkit.dumps(doc)


def save(path: Path, expected_hash: str, changes: dict[Setting, object]) -> None:
    """Valide comme le contrôleur, puis remplace le fichier d'un seul coup."""
    with _write_lock:
        text = path.read_text()
        if config.text_hash(text) != expected_hash:
            raise SettingsError("La configuration a changé entre-temps. Vérifier les valeurs et recommencer.")
        new = edited(text, changes)
        try:
            config.parse(new, path)
        except Exception as exc:
            raise SettingsError(f"Configuration refusée : {exc}") from exc
        replace_file(path, new, path.stat().st_mode & 0o777)


def replace_file(path: Path, text: str, mode: int) -> None:
    # Fichier temporaire dans le même dossier, puis renommage : le contrôleur ne
    # voit jamais un fichier à moitié écrit, même après une coupure de courant.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
