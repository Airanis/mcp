"""Music for musicians, without any service: a metronome, guitar tablatures (shown, read from ASCII, transposed) and
chord shapes. Everything is shown as a widget the app draws (metronome that sounds on the phone, tablature).
`python -m airanis_servers.music` (MUSIC_MCP_PORT, 8423).

Tablature widget: {"tuning": ["E", "A", …] lowest string first, "notes": [{"t": column, "s": string (0 = lowest),
"f": fret}], "bars": [columns starting a bar], "chords": [{"t", "name"}], "tempo", "capo"}.
"""
from __future__ import annotations

import re
from typing import Annotated

from airanis_mcp import McpService, tool

NOTES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
TUNINGS = {"standard": "E A D G B E", "drop-d": "D A D G B E", "half-step": "Eb Ab Db Gb Bb Eb",
           "whole-step": "D G C F A D", "open-g": "D G D G B D", "open-d": "D A D F# A D", "dadgad": "D A D G A D",
           "bass": "E A D G", "bass-5": "B E A D G", "ukulele": "G C E A", "7-string": "B E A D G B E"}
MAX_FRET = 24
MAX_NOTES = 4000
# Chord shapes, lowest string first, None = not played. E shape: root on the 6th string; A shape: on the 5th.
E_SHAPES = {"": [0, 2, 2, 1, 0, 0], "m": [0, 2, 2, 0, 0, 0], "7": [0, 2, 0, 1, 0, 0], "m7": [0, 2, 0, 0, 0, 0],
            "maj7": [0, 2, 1, 1, 0, 0], "sus4": [0, 2, 2, 2, 0, 0], "5": [0, 2, 2, None, None, None]}
A_SHAPES = {"": [None, 0, 2, 2, 2, 0], "m": [None, 0, 2, 2, 1, 0], "7": [None, 0, 2, 0, 2, 0], "m7": [None, 0, 2, 0, 1, 0],
            "maj7": [None, 0, 2, 1, 2, 0], "sus2": [None, 0, 2, 2, 0, 0], "sus4": [None, 0, 2, 2, 3, 0],
            "dim": [None, 0, 1, 2, 1, None], "5": [None, 0, 2, 2, None, None]}
OPEN = {"C": [None, 3, 2, 0, 1, 0], "C7": [None, 3, 2, 3, 1, 0], "Cmaj7": [None, 3, 2, 0, 0, 0], "D": [None, None, 0, 2, 3, 2],
        "Dm": [None, None, 0, 2, 3, 1], "D7": [None, None, 0, 2, 1, 2], "Dsus4": [None, None, 0, 2, 3, 3],
        "Dsus2": [None, None, 0, 2, 3, 0], "G": [3, 2, 0, 0, 0, 3], "G7": [3, 2, 0, 0, 0, 1], "Fmaj7": [None, None, 3, 2, 1, 0]}
CHORD = re.compile(r"^([A-G])([#b]?)(m(?!aj)|)(maj7|m7|7|sus2|sus4|dim|5|)$")


class TabError(ValueError):
    pass


def pitch_class(name: str) -> int:
    m = re.fullmatch(r"\s*([A-Ga-g])([#b]?)\s*", name or "")
    if not m:
        raise TabError(f"unknown note {name!r}")
    return (NOTES[m.group(1).upper()] + {"#": 1, "b": -1}.get(m.group(2), 0)) % 12


def tuning_of(value) -> list[str]:
    """A tuning by name (standard, drop-d…) or as notes, lowest string first ("D A D G B E")."""
    if isinstance(value, list):
        names = [str(v) for v in value]
    else:
        names = TUNINGS.get(str(value or "standard").strip().lower(), str(value or "")).replace(",", " ").split()
    if not 3 <= len(names) <= 8:
        raise TabError("a tuning has 3 to 8 strings")
    for n in names:
        pitch_class(n)
    return [n[0].upper() + n[1:] for n in names]


def open_pitches(tuning: list[str]) -> list[int]:
    """MIDI pitch of each open string: the lowest around E2 (B1 for a 5-string bass), each next one above the one before."""
    if [pitch_class(n) for n in tuning] == [7, 0, 4, 9]:
        return [67, 60, 64, 69]                                     # ukulele, re-entrant: G4 C4 E4 A4
    base = 28 if len(tuning) <= 5 else 40                           # bass around E1, guitar around E2
    out = [base + (pitch_class(tuning[0]) - 4 + 6) % 12 - 6]
    for n in tuning[1:]:
        p = out[-1] + (pitch_class(n) - out[-1]) % 12
        out.append(p if p > out[-1] else p + 12)
    return out


def parse_ascii(text: str) -> tuple[list[str], list[dict], list[int]]:
    """An ASCII tab ("e|--0--3-|", highest string on top) → tuning (lowest first), notes and bar starts."""
    rows = []
    for line in (text or "").splitlines():
        m = re.match(r"^\s*([A-Ga-g][#b]?)?\s*([|:])(.*)$", line)
        if m and re.search(r"[-0-9]", m.group(3)) and set(m.group(3)) <= set("-0123456789|:hpbr/\\~x()<>^ .*"):
            rows.append((m.group(1) or "", m.group(3)))
        elif rows and len(rows) >= 3:
            break                                                    # the first system only would mix voices; stop
    if len(rows) < 3:
        raise TabError("no tablature found: one line per string, like e|--0--3--|")
    count = len(rows)
    given = [r[0] for r in rows][::-1]
    default = tuning_of("standard" if count == 6 else "7-string" if count == 7 else "bass" if count == 4 else "bass-5" if count == 5 else "standard")
    tuning = [g or d for g, d in zip(given, default)] if all(given) or count in (4, 5, 6, 7) else given
    tuning = [t[0].upper() + t[1:] for t in tuning]
    width = max(len(r[1]) for r in rows)
    body = [r[1].ljust(width, "-") for r in rows]
    notes, bars, t, pos = [], [], 0, 0
    while pos < width:
        column = [b[pos] for b in body]
        if all(ch in "|:" for ch in column):
            if t and (not bars or bars[-1] != t):
                bars.append(t)
            pos += 1
            continue
        found = False
        step = 1
        for k, b in enumerate(body):
            if b[pos].isdigit() and (pos == 0 or not b[pos - 1].isdigit()):
                end = pos
                while end < width and b[end].isdigit() and end - pos < 2:
                    end += 1
                notes.append({"t": t, "s": count - 1 - k, "f": int(b[pos:end])})
                step = max(step, end - pos)
                found = True
        pos += step
        if found:
            t += 1
        if len(notes) > MAX_NOTES:
            raise TabError(f"more than {MAX_NOTES} notes")
    if not notes:
        raise TabError("the tablature holds no fret number")
    return tuning, notes, [b for b in bars if b < t]               # a closing bar line starts nothing


def check_notes(notes, strings: int) -> list[dict]:
    if not isinstance(notes, list) or not notes:
        raise TabError("notes must be a non-empty list")
    if len(notes) > MAX_NOTES:
        raise TabError(f"more than {MAX_NOTES} notes")
    out = []
    for i, n in enumerate(notes):
        try:
            t, s, f = int(n["t"]), int(n["s"]), int(n["f"])
        except (KeyError, TypeError, ValueError):
            raise TabError(f"notes[{i}] needs t, s and f as numbers")
        if not (0 <= s < strings and 0 <= f <= MAX_FRET and 0 <= t <= 100000):
            raise TabError(f"notes[{i}] out of range (string 0 to {strings - 1}, fret 0 to {MAX_FRET})")
        out.append({"t": t, "s": s, "f": f})
    return out


def transpose(notes: list[dict], tuning: list[str], semitones: int, new_tuning: list[str] | None = None) -> tuple[list[dict], int]:
    """Moves every note by semitones (and/or onto another tuning with as many strings): same string when the fret
    stays playable, else the nearest string where it is. Returns the notes and how many could not be placed."""
    old, new = open_pitches(tuning), open_pitches(new_tuning or tuning)
    out, lost = [], 0
    for n in notes:
        p = old[n["s"]] + n["f"] + semitones
        order = sorted(range(len(new)), key=lambda s: (abs(s - n["s"]), -s))
        for s in order:
            if 0 <= p - new[s] <= MAX_FRET and not any(o["t"] == n["t"] and o["s"] == s for o in out):
                out.append({"t": n["t"], "s": s, "f": p - new[s]})
                break
        else:
            lost += 1
    return out, lost


def chord_shape(name: str) -> list[int | None]:
    """Fingering of a chord in standard tuning, lowest string first: open position when there is one, else the lowest
    barre (E or A shape)."""
    m = CHORD.match(name.strip())
    if not m:
        raise TabError(f"unknown chord {name!r} (e.g. C, Am, G7, Fmaj7, Dsus4, Bdim, E5)")
    root = pitch_class(m.group(1) + m.group(2))
    quality = m.group(3) + m.group(4)
    key = NAMES[root] + quality
    for spelled in (key, (m.group(1) + m.group(2)) + quality):
        if spelled in OPEN:
            return OPEN[spelled]
    choices = []
    if quality in E_SHAPES:
        choices.append([None if f is None else f + (root - 4) % 12 for f in E_SHAPES[quality]])
    if quality in A_SHAPES:
        choices.append([None if f is None else f + (root - 9) % 12 for f in A_SHAPES[quality]])
    if not choices:
        raise TabError(f"no shape for {name!r}")
    return min(choices, key=lambda c: max(f for f in c if f is not None))


class Music(McpService):
    name = "music"
    port = 8423
    instructions = ("A metronome that sounds on the phone, guitar tablatures and chord shapes. They are drawn under the "
                    "answer: never copy them again as text.")

    @tool(readonly=True)
    def metronome(self, bpm: Annotated[int, "Tempo, 20 to 300 beats per minute"] = 100,
                  beats: Annotated[int, "Beats per bar (3 for a waltz, 4 most often, 6 for 6/8)"] = 4,
                  subdivision: Annotated[int, "Clicks per beat: 1, 2 (eighths), 3 (triplets) or 4 (sixteenths)"] = 1,
                  accent: Annotated[bool, "A stronger click on the first beat"] = True) -> str:
        """Shows a metronome the person starts on their phone (tempo changeable, tap tempo)."""
        bpm, beats, subdivision = max(20, min(300, int(bpm))), max(1, min(16, int(beats))), max(1, min(4, int(subdivision)))
        return self.widget("metronome", {"bpm": bpm, "beats": beats, "subdivision": subdivision, "accent": bool(accent)},
                           text=f"Metronome shown: {bpm} bpm, {beats} beats per bar.")

    @tool(readonly=True)
    def show_tablature(self, tab: Annotated[str, "An ASCII tablature (one line per string, highest on top, e.g. e|--0--3--|); "
                                                 "empty when notes are given"] = "",
                       notes: Annotated[list[dict] | None, "Or the notes: {\"t\": column, \"s\": string (0 = lowest), \"f\": fret}"] = None,
                       tuning: Annotated[str, "standard, drop-d, half-step, whole-step, open-g, open-d, dadgad, bass, bass-5, "
                                              "ukulele, 7-string, or notes lowest first (\"D A D G B E\")"] = "",
                       transpose_by: Annotated[int, "Semitones to move it up (+) or down (-)"] = 0,
                       to_tuning: Annotated[str, "Rewrite it for another tuning (same number of strings)"] = "",
                       capo: Annotated[int, "Capo fret to show (the frets are counted from it)"] = 0,
                       tempo: Annotated[int, "Tempo in bpm, to offer a metronome with it; 0 = none"] = 0,
                       title: Annotated[str, "Title"] = "") -> str:
        """Shows a guitar (bass, ukulele…) tablature, read from ASCII or from notes, possibly transposed or moved to another
        tuning, with a metronome at its tempo."""
        try:
            if tab.strip():
                found, cells, bars = parse_ascii(tab)
                strings = tuning_of(tuning) if tuning else found
                if len(strings) != len(found):
                    raise TabError(f"the tablature has {len(found)} strings, the tuning {len(strings)}")
            else:
                strings = tuning_of(tuning or "standard")
                cells, bars = check_notes(notes, len(strings)), []
            lost = 0
            target = tuning_of(to_tuning) if to_tuning else None
            if target and len(target) != len(strings):
                raise TabError("to_tuning needs as many strings")
            if transpose_by or target:
                cells, lost = transpose(cells, strings, int(transpose_by), target)
                strings = target or strings
        except TabError as exc:
            return f"No tablature: {exc}"
        data = {"tuning": strings, "notes": cells, "bars": bars}
        if capo > 0:
            data["capo"] = min(int(capo), 12)
        if tempo > 0:
            data["tempo"] = max(20, min(300, int(tempo)))
        moved = (f", moved by {transpose_by:+d} semitones" if transpose_by else "") + (f", for {' '.join(strings)}" if target else "")
        warn = f" {lost} note(s) could not be placed on the neck." if lost else ""
        return self.widget("tablature", data, title=title.strip(),
                           text=f"Tablature shown ({len(cells)} notes, tuning {' '.join(strings)}{moved}).{warn}")

    @tool(readonly=True)
    def chord_shapes(self, chords: Annotated[str, "Chords separated by spaces or commas (C Am F G, Bb7, F#m…)"],
                     title: Annotated[str, "Title"] = "") -> str:
        """Shows how to play chords on a guitar in standard tuning (open position, else a barre), as a tablature with
        one column per chord."""
        names = [c for c in re.split(r"[\s,;|]+", chords or "") if c][:24]
        if not names:
            return "No chord given."
        notes, labels, bad = [], [], []
        for name in names:
            try:
                shape = chord_shape(name)
            except TabError:
                bad.append(name)
                continue
            t = len(labels) * 2
            labels.append({"t": t, "name": name})
            notes += [{"t": t, "s": s, "f": f} for s, f in enumerate(shape) if f is not None]
        if not labels:
            return "No known chord: " + ", ".join(bad)
        data = {"tuning": tuning_of("standard"), "notes": notes, "bars": [], "chords": labels}
        warn = f" Unknown: {', '.join(bad)}." if bad else ""
        return self.widget("tablature", data, title=title.strip(),
                           text=f"Chord shapes shown: {', '.join(l['name'] for l in labels)}.{warn}")


if __name__ == "__main__":
    Music().run()
