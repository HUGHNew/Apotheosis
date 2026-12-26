"""One native profile, mapped to slot zero in a fresh bridge game. Only commit after a clean exit."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import zipfile

from . import gamedir, saves

SLOTS = "STSSaveSlots"
STATS = "STSDataVagabond"
DISPLAY = "info.displayconfig"
SETTINGS = ("STSGameplaySettings", "STSSound", "STSInputSettings", "STSInputSettings_Controller", "STSBetaCardPreference")
WRITABLE = ("STSUnlocks", "STSUnlockProgress", "STSPlayer", STATS, "STSAchievements",
            "STSSeenCards", "STSSeenRelics", "STSSeenBosses", *SETTINGS)
# Completion and total playtime include the other characters.
READ_ONLY = ("STSDataTheSilent", "STSDataDefect", "STSDataWatcher")
SLOT_KEYS = ("PROFILE_NAME", "COMPLETION", "PLAYTIME")
RUN_KEYS = ("ascension", "final_act", "local_seeded", "local_prefs", "resume")


def preferences(jar: Path) -> Path:
    game = jar.parent
    beta = game / "betaPreferences"
    standard = game / "preferences"
    if jar.is_file():
        try:
            with zipfile.ZipFile(jar) as archive:
                build = archive.read("build.properties")
                if re.search(rb"(?im)^distributor\s*=\s*gog\s*$", build):
                    return beta
                # shortcut: Settings.<clinit> sets isDev, isBeta, isAlpha, isModded in order, revisit if the build changes.
                settings = archive.read("com/megacrit/cardcrawl/core/Settings.class")
                flags = re.search(rb"\xb8..\xb3..[\x03\x04]\xb3..([\x03\x04])\xb3..[\x03\x04]\xb3..\x03\xb3..",
                                  settings, re.S)
                if flags:
                    return beta if flags[1] == b"\x04" else standard
        except KeyError:
            pass  # Older builds with only one profile directory.
        except zipfile.BadZipFile as e:
            raise ValueError(f"unreadable game jar: {jar}") from e
    if (beta / SLOTS).exists():
        if (standard / SLOTS).exists():
            raise ValueError("both preferences and betaPreferences have profiles; verify the active game build")
        return beta
    return standard


def _read(path: Path) -> bytes | None:
    if path.is_symlink():
        raise ValueError(f"unexpected symlink: {path}")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _object(raw: bytes, name: str) -> dict:
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as e:
        raise ValueError(f"{name}: invalid JSON ({e})") from e
    if not isinstance(data, dict):
        raise ValueError(f"{name}: expected a JSON object")
    return data


def _prefs(raw: bytes, name: str) -> dict:
    data = _object(raw, name)
    if not all(isinstance(v, str) for v in data.values()):
        raise ValueError(f"{name}: expected string values")
    return data


def _encode(data: dict) -> bytes:
    return json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")


def _display(raw: bytes) -> list[str]:
    lines = raw.decode("ascii").splitlines()
    if (len(lines) != 6 or not all(s.isdecimal() and 0 < int(s) < 2**31 for s in lines[:3])
            or not all(s in ("true", "false") for s in lines[3:])):
        raise ValueError(f"invalid {DISPLAY}: expected width, height, FPS, fullscreen, borderless and vsync")
    return lines


def _display_bytes(lines: list[str]) -> bytes:
    return ("\n".join(lines) + "\n").encode("ascii")


def _active(game: Path, prefix: str) -> list[Path]:
    try:
        files = list((game / "saves").iterdir())
    except FileNotFoundError:
        return []
    return sorted(p for p in files if p.name.endswith(".autosave")
                  and not re.match(r"floor\d+_(enter_|after_fight_|after_neow)", p.name.removeprefix(prefix))
                  and (p.name.startswith(prefix) if prefix else not re.match(r"\d+_", p.name)))


def _level(stats: dict, requested: int | None) -> int:
    # UnlockTracker gates A1 on WIN_COUNT. A first victory need not write ASCENSION_LEVEL.
    first = 1 if int(stats.get("WIN_COUNT", "0")) > 0 else 0
    maximum = int(stats.get("ASCENSION_LEVEL", first))
    last = int(stats.get("LAST_ASCENSION_LEVEL", str(maximum))) if maximum else 0
    if not 0 <= last <= maximum <= 20:
        raise ValueError(f"invalid Ironclad ascension A{last} (maximum A{maximum})")
    if requested is not None and not 0 <= requested <= maximum:
        raise ValueError(f"--ascension {requested}: choose A0 to A{maximum}")
    return last if requested is None else requested


def _validate_save(data: dict, filename: str) -> None:
    why = saves.refusal(data, filename)
    if why:
        raise ValueError(why)
    if (type(data["seed"]) is not int or not -(1 << 63) <= data["seed"] < 1 << 63
            or type(data["floor_num"]) is not int or data["floor_num"] < 0
            or type(data.get("act_num", 1)) is not int or not 1 <= data.get("act_num", 1) <= 4
            or not isinstance(data.get("current_room"), str) or not data["current_room"]
            or not isinstance(data.get("cards"), list) or not isinstance(data.get("relics"), list)
            or type(data.get("is_final_act_on")) is not bool or type(data.get("seed_set")) is not bool
            or type(data.get("is_ascension_mode")) is not bool
            or type(data.get("ascension_level")) is not int or not 0 <= data["ascension_level"] <= 20):
        raise ValueError(f"{filename}: incomplete or invalid game save")


def _validate_prefs(name: str, data: dict) -> None:
    if name == SLOTS:
        completion = float(data.get("COMPLETION", "0"))
        if not math.isfinite(completion) or completion < 0 or int(data.get("PLAYTIME", "0")) < 0:
            raise ValueError("invalid completion or playtime")
    elif name == STATS:
        _level(data, None)
    elif name == "STSPlayer":
        for key in gamedir.FINAL_ACT_PREFS:
            if data.get(key, "false") not in ("true", "false"):
                raise ValueError(f"invalid {key}")


class LocalProfile:
    def __init__(self, jar: Path, slot: int):
        if slot not in (0, 1, 2):
            raise ValueError("choose slot 0, 1 or 2")
        self.slot = slot
        self.prefix = prefix = f"{slot}_" if slot else ""
        self.root = jar.parent
        self.dir = preferences(jar)
        self.history = self.root / "runs" / (prefix + "IRONCLAD")
        self._check_directories()
        self.paths = {name: self.dir / (prefix + name) for name in WRITABLE + READ_ONLY}
        self.paths[SLOTS] = self.dir / SLOTS
        self.original = {p: _read(p) for p in self.paths.values()}
        self.prefs = {}
        for name, path in self.paths.items():
            raw = self.original[path]
            self.prefs[name] = {} if raw is None else _prefs(raw, path.name)
        slots = self.prefs[SLOTS]
        self.name = slots.get(prefix + "PROFILE_NAME", "")
        if not self.name.strip():
            raise ValueError(f"no PROFILE_NAME in {self.paths[SLOTS]}; create the slot in the game first")
        self.slot_data = {k: slots[prefix + k] for k in SLOT_KEYS if prefix + k in slots}
        _validate_prefs(SLOTS, self.slot_data)
        _validate_prefs(STATS, self.prefs[STATS])
        _validate_prefs("STSPlayer", self.prefs["STSPlayer"])
        self.active = _active(self.root, prefix)
        if len(self.active) > 1:
            raise ValueError("multiple active saves: " + ", ".join(p.name for p in self.active))
        self.save = self.root / "saves" / saves.save_name(slot=slot)
        self.context = ""
        if self.active:
            path = self.active[0]
            character = path.stem.removeprefix(prefix)
            if character != "IRONCLAD":
                try:
                    floor = saves.read(path)[1]["floor_num"]
                except (ValueError, OSError):
                    floor = "?"
                raise ValueError(f"{character} floor {floor}: only IRONCLAD is supported")
        raw = self.original[self.save] = _read(self.save)
        self.resume_raw = raw
        self.pending = gamedir.repo_root() / "runs/bridge" / f"local-{slot}.pending"
        self.previous = None
        self.marker = None
        self.records = sorted(p.name for p in self.history.glob("*.run"))
        if bool(self.active) != (raw is not None):
            raise ValueError("save changed during inspection")
        if raw is not None:
            try:
                data = saves.decode(raw)
                self.context = f"IRONCLAD floor {data['floor_num']}"
                _validate_save(data, self.save.name)
            except ValueError as e:
                raise ValueError(f"{self.save.name} {self.context}: {e}") from e
        profile = json.loads((gamedir.repo_root() / "data/profile/profile.json").read_bytes())
        display = self.root / DISPLAY
        raw = self.original[display] = _read(display)
        self.display = _display(raw) if raw is not None else profile["display_config"]
        fixed = profile["prefs"]
        self.unlocks = {
            "STSUnlocks": {k: "2" for k in fixed["STSUnlocks"] if k not in ("The Silent", "Defect", "Watcher")},
            "STSUnlockProgress": fixed["STSUnlockProgress"],
            "STSSeenBosses": fixed["STSSeenBosses"],
        }
        for name, values in self.unlocks.items():
            for key in values:
                if key in self.prefs[name] and not self.prefs[name][key].isdecimal():
                    raise ValueError(f"{name}: invalid {key}")
        self.needs_unlocks = any(not values.items() <= self.prefs[name].items() for name, values in self.unlocks.items())
        if self.active and self.needs_unlocks:
            raise ValueError(f"{self.context}: missing unlocks; finish or abandon the run yourself in the game first")

    def new_run(self, requested: int | None) -> tuple[int, bool]:
        return _level(self.prefs[STATS], requested), gamedir.FINAL_ACT_PREFS.items() <= self.prefs["STSPlayer"].items()

    def _check_directories(self) -> None:
        for path in (self.dir, self.root / "saves", self.history.parent, self.history):
            if path.is_symlink():
                raise ValueError(f"unexpected symlink: {path}")

    def _manifest(self) -> dict:
        manifest = {}
        for path, raw in self.original.items():
            rel = path.relative_to(self.root)
            manifest[rel.as_posix()] = None if raw is None else hashlib.sha256(raw).hexdigest()
        return {"slot": self.slot, "sha256": manifest, "root": str(self.root), "history": self.records}

    def backup(self, out: Path) -> None:
        self.backup_dir = out / "local-backup"
        self.game = out / "local-game"
        self.backup_dir.mkdir(mode=0o700)
        for path, raw in self.original.items():
            if raw is not None:
                target = self.backup_dir / path.relative_to(self.root)
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(raw)
        (self.backup_dir / "manifest.json").write_bytes(_encode(self._manifest()))

    def begin(self, job: dict) -> None:
        """Leave a slot-specific pointer even if the launcher never gets to run its cleanup."""
        self.check_source()
        self.marker = _encode({"run": self.game.parent.name, **{k: job.get(k) for k in ("seed_long", *RUN_KEYS)}})
        _replace(self.pending, self.marker, self.previous)

    def finish(self, *, launched=True) -> None:
        _replace(self.pending, None if launched else self.previous, self.marker)

    def resume_path(self, recover: bool) -> Path | None:
        self.previous = _read(self.pending)
        if self.previous is None:
            if recover:
                raise ValueError("no pending local session to recover")
            return self.save if self.active else None
        marker = _object(self.previous, self.pending.name)
        name = marker.get("run")
        if (not isinstance(name, str) or not name or Path(name).name != name or name == ".."
                or any(k not in marker for k in ("seed_long", *RUN_KEYS))):
            raise ValueError(f"invalid pending session: {self.pending}")
        out = self.pending.parent / name
        if not recover:
            raise ValueError(f"unfinished session {out}. Close the previous game and launcher, then run "
                             f"./play --use-local {self.slot} --recover-local. To keep the native slot instead, "
                             f"move {self.pending} aside")
        manifest = out / "local-backup/manifest.json"
        if _read(manifest) != _encode(self._manifest()):
            raise ValueError(f"native profile or backup changed since {out}")
        self.game = out / "local-game"
        raw = _read(out / "result.json")
        result = _object(raw, "result.json") if raw is not None else {}
        seed = self._verified_seed(marker)
        self.resume_raw, facts = self._autosave(marker, seed, result, interrupted=True)
        self.context = f"recovered IRONCLAD floor {facts['floor']}"
        return self.game / "saves" / saves.save_name()

    def stage(self, *, window=None, fullscreen=False, fps=None, screen_shake=False) -> None:
        prefs = self.prefs.copy()
        prefs[SLOTS] = dict(self.slot_data, DEFAULT_SLOT="0")
        # Keep the bridge's data upload disabled without changing the player's opt-in.
        prefs["STSGameplaySettings"] = {**prefs["STSGameplaySettings"], "Upload Data": "false"}
        self.shake_override = screen_shake
        if screen_shake:
            prefs["STSGameplaySettings"]["Screen Shake"] = "true"
        display = self.display.copy()
        if window is not None or fullscreen:
            display[:2] = map(str, gamedir.FULLSCREEN_SIZE if fullscreen else window)
            display[3:5] = ["true" if fullscreen else "false", "false"]
        if fps is not None:
            display[2], display[5] = str(fps), "false"
        self.fullscreen_override = fullscreen
        self.started_display = display
        (self.game / DISPLAY).write_bytes(_display_bytes(display))
        if self.needs_unlocks:
            for name, values in self.unlocks.items():
                prefs[name] = {**prefs[name], **values}
        for directory in gamedir.PREFS_DIRS:
            for name, data in prefs.items():
                (self.game / directory / name).write_bytes(_encode(data))
        if self.resume_raw is not None:
            saves.place(self.resume_raw, self.game)

    def check_source(self) -> None:
        self._check_directories()
        if _active(self.root, self.prefix) != self.active:
            raise ValueError("native autosave set changed")
        if sorted(p.name for p in self.history.glob("*.run")) != self.records:
            raise ValueError("native history changed")
        for path, raw in self.original.items():
            if _read(path) != raw:
                raise ValueError(f"native file changed: {path}")

    def _progress(self) -> dict[Path, bytes]:
        changes = {}
        display = _display((self.game / DISPLAY).read_bytes())
        # Fullscreen replaces the launcher's sentinel with the desktop size on startup.
        if self.fullscreen_override and display[3:5] == self.started_display[3:5]:
            display[:2], display[3:5] = self.display[:2], self.display[3:5]
        for i in (2, 5):
            if display[i] == self.started_display[i]:
                display[i] = self.display[i]
        if display != self.display:
            changes[self.root / DISPLAY] = _display_bytes(display)
        for name in (*WRITABLE, SLOTS):
            source = self.paths[name]
            old = self.prefs[name]
            data = _prefs((self.game / self.dir.name / name).read_bytes(), name)
            _validate_prefs(name, data)
            if name == SLOTS:
                if data.get("PROFILE_NAME") != self.name or data.get("DEFAULT_SLOT") != "0":
                    raise ValueError("the game changed profiles")
                data = {self.prefix + k: data[k] for k in ("COMPLETION", "PLAYTIME") if k in data}
            elif name == "STSPlayer" and data.get("name") not in (self.name, old.get("name")):
                raise ValueError("the player name changed")
            elif name in self.unlocks and not self.unlocks[name].items() <= data.items():
                raise ValueError(f"incomplete {name}")
            if name == "STSGameplaySettings":
                overrides = ["Upload Data"]
                if self.shake_override and data.get("Screen Shake") == "true":
                    overrides.append("Screen Shake")
                for key in overrides:
                    if key in old:
                        data[key] = old[key]
                    else:
                        data.pop(key, None)
            # Resetting a setting to its default can remove its key entirely.
            merged = data if name in SETTINGS else {**old, **data}
            if merged != old:
                changes[source] = _encode(merged)
        return changes

    def _verified_seed(self, job: dict) -> int:
        actual = _object((self.game.parent / "job.json").read_bytes(), "job.json")
        seed = actual.get("seed_long")
        if (actual.get("local_verified") is not True or type(seed) is not int or not seed
                or job.get("seed_long") not in (None, seed) or actual.get("local_slot") != self.slot
                or any(actual.get(k) != job.get(k) for k in RUN_KEYS)):
            raise ValueError("the agent did not verify this run")
        return seed

    def _autosave(self, job: dict, seed: int, result: dict, interrupted: bool) -> tuple[bytes, dict]:
        path = self.game / "saves" / saves.save_name()
        if (result.get("ok") or result.get("outcome") or result.get("engine_kind") == "TERMINAL"
                or (self.game / "local-finish").exists() or (self.game / "local-ended").exists()
                or interrupted and (self.game / "local-menu").exists()
                or any((self.game / "runs/IRONCLAD").glob("*.run")) or _active(self.game, "") != [path]):
            raise ValueError("no unambiguous in-progress save")
        raw = _read(path)
        if raw is None:
            raise ValueError("missing autosave")
        data = saves.decode(raw)
        _validate_save(data, path.name)
        facts = saves.facts(data, path.name)
        if (facts["seed_long"] != seed or facts["ascension"] != job["ascension"]
                or facts["final_act"] != bool(job.get("final_act"))
                or facts["floor"] < (job.get("resume") or {}).get("floor", 0)
                or data["seed_set"] != job["local_seeded"] or data.get("name") != self.name):
            raise ValueError("the autosave does not match this run")
        if interrupted:
            saves.verify_latest(self.game.parent, raw, facts)
        elif (self.game.parent / "saves" / saves.INDEX).is_file():
            floors = [entry.get("floor") for entry in saves.index(self.game.parent)]
            if any(type(floor) is not int for floor in floors):
                raise ValueError("invalid checkpoint floor")
            if facts["floor"] < max(floors):
                raise ValueError("the game left an autosave older than the latest checkpoint")
        return raw, facts

    def commit(self, job: dict, result: dict | None, *, interrupted=False) -> dict | None:
        if self.marker is not None and _read(self.pending) != self.marker:
            raise ValueError("another session took over the slot")
        if not (self.game / "local-closed").is_file():
            raise ValueError("no clean shutdown after flushing saves")
        seed = self._verified_seed(job)
        changes = self._progress()
        saved = None
        if interrupted or result is None or result.get("class") == "manual" or result.get("why") == "the game closed stdin":
            raw, facts = self._autosave(job, seed, result or {}, interrupted)
            if raw != self.original[self.save]:
                changes[self.save] = raw
            saved = dict(ok=True, outcome="SAVED", floor=facts["floor"], hp=facts["hp"][0])
        else:
            active = _active(self.game, "")
            records = list((self.game / "runs/IRONCLAD").glob("*.run"))
            outcome = result.get("outcome")
            if (not result.get("ok") or outcome not in ("VICTORY", "DEATH") or active
                    or not (self.game / "local-menu").is_file() or len(records) != 1):
                raise ValueError("incomplete settlement; expected a return to menu and one history record")
            record, = records
            raw = record.read_bytes()
            run = _object(raw, record.name)
            if (run.get("character_chosen") != "IRONCLAD" or str(run.get("seed_played")) != str(seed)
                    or type(result.get("floor")) is not int or result["floor"] < job.get("resume", {}).get("floor", 0)
                    or run.get("ascension_level") != job["ascension"] or run.get("victory") is not (outcome == "VICTORY")
                    or run.get("floor_reached") != result.get("floor") or str(run.get("timestamp")) != record.stem
                    or not record.stem.isdecimal() or run.get("is_daily") or run.get("is_trial")):
                raise ValueError(f"{record.name} does not match this run")
            target = self.history / record.name
            if _read(target) is not None:
                raise ValueError(f"history already exists: {target}")
            self.original[target] = None
            changes[target] = raw
            if self.active:
                changes[self.save] = None
        self.check_source()
        written = []
        try:
            for path, data in changes.items():
                _replace(path, data, self.original[path])
                written.append(path)
        except BaseException as error:
            failed = []
            for path in reversed(written):
                try:
                    _replace(path, self.original[path], changes[path])
                except (OSError, ValueError) as e:
                    failed.append(str(e))
            status = "rollback failed: " + ", ".join(failed) if failed else "rollback complete"
            raise ValueError(f"{error}; {status}") from error
        return saved


def _replace(path: Path, raw: bytes | None, expected: bytes | None) -> None:
    if raw is None:
        if _read(path) != expected:
            raise ValueError(f"native file changed: {path}")
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if expected is None:
            os.link(tmp, path)  # atomic create, never replace a racing history file
        elif _read(path) == expected:
            os.replace(tmp, path)
        else:
            raise ValueError(f"native file changed: {path}")
    finally:
        tmp.unlink(missing_ok=True)
