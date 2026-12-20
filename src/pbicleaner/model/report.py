"""Format-agnostic representation of a Power BI report (PBIR or legacy layout)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class FieldRef:
    """A reference from a report artifact to a semantic-model object.

    kind:
      - ``column``          table + name
      - ``measure``         table + name (table is the *home table hint*)
      - ``hierarchy``       table + name
      - ``hierarchy_level`` table + name (hierarchy) + level
      - ``variation_level`` auto date/time: table + name (source column) + level
                            (+ variation name in ``hierarchy``)
      - ``table``           table only (e.g. ``SourceRef`` used alone)
    """

    kind: str
    table: str
    name: Optional[str] = None
    level: Optional[str] = None
    hierarchy: Optional[str] = None
    context: str = "field"  # field | filter | sort | format | title | tooltip ...

    def label(self) -> str:
        if self.kind == "table":
            return f"'{self.table}'"
        base = f"'{self.table}'[{self.name}]"
        if self.level:
            base += f".{self.level}"
        return base


@dataclass
class ReportFilter:
    scope: str  # report | page | visual
    owner_id: str
    name: Optional[str]
    filter_type: Optional[str]  # Categorical | Advanced | TopN | RelativeDate ...
    refs: list[FieldRef] = field(default_factory=list)
    is_hidden: bool = False
    is_locked: bool = False


@dataclass
class Visual:
    id: str
    page_id: str
    visual_type: Optional[str]
    title: Optional[str] = None
    refs: list[FieldRef] = field(default_factory=list)
    filters: list[ReportFilter] = field(default_factory=list)
    is_hidden: bool = False
    is_group: bool = False
    parent_group: Optional[str] = None
    source_file: Optional[str] = None
    has_query: bool = False  # the visual sends a query to the model (fields bound)


@dataclass
class Page:
    id: str
    display_name: str
    ordinal: int = 0
    is_hidden: bool = False
    page_type: Optional[str] = None  # tooltip | drillthrough | None
    visuals: list[Visual] = field(default_factory=list)
    filters: list[ReportFilter] = field(default_factory=list)
    source_file: Optional[str] = None


@dataclass
class Bookmark:
    id: str
    display_name: str
    page_id: Optional[str] = None
    refs: list[FieldRef] = field(default_factory=list)
    target_visuals: list[str] = field(default_factory=list)
    group: Optional[str] = None
    source_file: Optional[str] = None
    # visual states recorded by the bookmark: [{page, visual, visual_type, order_by}]
    visual_states: list[dict] = field(default_factory=list)


@dataclass
class CustomVisualDecl:
    """Custom visual declared by the report (``publicCustomVisuals`` or a private package)."""

    name: str  # visual type id, e.g. AdvanceCardE03760C5AB684758B56AA29F9E6C257B
    source: str = "public"  # public (AppSource, publicCustomVisuals) | private (resourcePackages)


@dataclass
class ReportMeasureDef:
    """Report-level measure (thin reports: reportExtensions.json / modelExtensions)."""

    table: str
    name: str
    expression: str
    format_string: Optional[str] = None


@dataclass
class DatasetReference:
    kind: str  # byPath | byConnection | embedded
    path: Optional[str] = None
    connection: Optional[str] = None


@dataclass
class Report:
    name: str
    format: str  # pbir | legacy
    pages: list[Page] = field(default_factory=list)
    filters: list[ReportFilter] = field(default_factory=list)  # report-level
    bookmarks: list[Bookmark] = field(default_factory=list)
    report_measures: list[ReportMeasureDef] = field(default_factory=list)
    dataset: Optional[DatasetReference] = None
    root_path: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    custom_visuals: list[CustomVisualDecl] = field(default_factory=list)

    @property
    def is_thin(self) -> bool:
        return bool(self.dataset and self.dataset.kind == "byConnection")

    def all_visuals(self):
        for p in self.pages:
            yield from p.visuals
