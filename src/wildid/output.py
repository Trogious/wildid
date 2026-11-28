"""Text-block writer for stdout. Pure formatting; the CLI decides where it goes.

MVP output is text only (plan D13). Table/CSV/JSON writers are post-MVP.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from wildid import __version__

SCORE_NOTE = (
    "scores are a softmax over the candidate set and are not comparable between runs "
    "with different candidates"
)


@dataclass(frozen=True, slots=True)
class Prediction:
    species: str
    common_name: str
    score: float
    genus: str = ""
    family: str = ""
    taxon_class: str = ""


@dataclass(frozen=True, slots=True)
class CandidateInfo:
    """What the classifier was allowed to choose from."""

    count: int
    place_label: str | None = None  # e.g. "Brazil › Mato Grosso"; None means the full TreeOfLife
    taxa: Sequence[str] = ()
    fetched: str | None = None  # ISO date of the geo list
    rank: str = "species"  # "genus" when --geo-rank genus widened the list
    auto_level: str | None = None  # --geo-auto: per-photo places at this admin level
    auto_places: int = 0

    @property
    def description(self) -> str:
        if self.auto_level is not None:
            return (
                f"per-photo GPS ({self.auto_level} level; {self.auto_places} place(s); "
                "see each block's place line)"
            )
        if self.place_label is None:
            return f"full TreeOfLife ({self.count:,} taxa)"
        parts = [self.place_label + (", genus level" if self.rank == "genus" else "")]
        if self.taxa:
            parts.append(",".join(self.taxa))
        if self.fetched:
            parts.append(f"fetched {self.fetched}")
        return f"{self.count:,} species ({'; '.join(parts)})"


def header(
    model: str, device: str, candidates: CandidateInfo, *, precision: str | None = None
) -> str:
    """The first stdout lines: what was run, and the score caveat."""
    runtime = f"device={device}" + (f" precision={precision}" if precision else "")
    line = f"wildid {__version__} | model={model} {runtime} | candidates={candidates.description}"
    return f"{line}\nnote: {SCORE_NOTE}"


def block(
    label: str,
    predictions: Sequence[Prediction],
    *,
    unconstrained: Prediction | None = None,
    in_candidates: bool | None = None,
    place_label: str | None = None,
    crop_line: str | None = None,
    opinion_line: str | None = None,
    place_line: str | None = None,
) -> str:
    """One result block: file label, ranked rows, then the optional crop, anomaly and
    second-opinion lines."""
    lines = [label]
    if not predictions:
        lines.append("  (no predictions)")
    species_w = max([len(p.species) for p in predictions] + [20])
    common_w = max([len(p.common_name or "-") for p in predictions] + [16])
    for i, p in enumerate(predictions, start=1):
        lines.append(
            f"  {i}. {p.species.ljust(species_w)}  {(p.common_name or '-').ljust(common_w)}"
            f"  {p.score:.3f}"
        )
    if place_line:
        lines.append(place_line)
    if crop_line:
        lines.append(crop_line)
    if unconstrained is not None:
        line = f"  unconstrained top-1: {unconstrained.species} ({unconstrained.score:.3f})"
        if in_candidates is False:
            where = f" {place_label}" if place_label else ""
            line += f"  \u26a0 not in{where} list"
        lines.append(line)
    if opinion_line:
        lines.append(opinion_line)
    return "\n".join(lines)


def candidates_from_document(document: dict) -> CandidateInfo:
    """The `candidates` entry of a run document back as the object `header` takes."""
    data = document.get("candidates") or {}
    return CandidateInfo(
        count=int(data.get("count") or 0),
        place_label=data.get("place_label"),
        taxa=tuple(data.get("taxa") or ()),
        fetched=data.get("fetched"),
        rank=data.get("rank") or "species",
        auto_level=data.get("auto_level"),
        auto_places=int(data.get("auto_places") or 0),
    )


def block_from_result(result: dict, *, label: str, place_label: str | None = None) -> str:
    """The text block of one successful entry of a run document, the form in which a result
    comes back from `wildid serve`: the lines the local path prints from its own objects."""
    predictions = [
        Prediction(
            species=str(p.get("species") or ""),
            common_name=str(p.get("common_name") or ""),
            score=float(p.get("score") or 0.0),
        )
        for p in result.get("predictions") or []
    ]
    unconstrained = None
    in_candidates = None
    if result.get("unconstrained"):
        other = result["unconstrained"]
        unconstrained = Prediction(
            species=str(other.get("species") or ""),
            common_name=str(other.get("common_name") or ""),
            score=float(other.get("score") or 0.0),
        )
        in_candidates = other.get("in_candidates")
    crop_text = None
    crop = result.get("crop")
    if crop is not None:
        size = crop.get("size")
        if crop.get("detected") and size:
            crop_text = (
                f"  crop: animal {float(crop.get('confidence') or 0.0):.2f} "
                f"\u2192 {size[0]}\u00d7{size[1]} px"
            )
        else:
            crop_text = "  crop: no animal detected, full frame used"
    opinion_text = None
    opinion = result.get("second_opinion")
    if opinion is not None:
        name = str(opinion.get("name") or "")
        # the common name follows a species name only, as in the local line
        species_name = "(" not in name and len(name.split()) == 2
        common = opinion.get("common_name")
        tail = f" \u2014 {common}" if species_name and common else ""
        verdict = str(opinion.get("verdict") or "")
        mark = "\u26a0 " if verdict == "disagrees" else ""
        score = float(opinion.get("score") or 0.0)
        opinion_text = f"  speciesnet: {name}{tail} ({score:.3f})  {mark}{verdict}"
    place = result.get("place") or {}
    return block(
        label,
        predictions,
        unconstrained=unconstrained,
        in_candidates=in_candidates,
        place_label=place.get("label") or place_label,
        crop_line=crop_text,
        opinion_line=opinion_text,
        place_line=place_line(place.get("label"), place.get("candidates"), place.get("note")),
    )


def place_line(label: str | None, candidates: int | None, note: str | None) -> str | None:
    """The `place:` line of an auto-geo block (None when the run had no auto-geo)."""
    if label is not None:
        count = f" ({candidates:,} species)" if candidates is not None else ""
        return f"  place: {label}{count}"
    if note is not None:
        return f"  place: {note} \u2192 full TreeOfLife"
    return None


def failures(failed: Sequence[tuple[str, str]]) -> str:
    """Summary of files that could not be loaded, as (label, reason) pairs."""
    if not failed:
        return ""
    lines = [f"{len(failed)} file(s) could not be loaded:"]
    lines.extend(f"  {label}: {reason}" for label, reason in failed)
    return "\n".join(lines)
