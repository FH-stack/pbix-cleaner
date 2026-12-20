"""Format-agnostic representation of a tabular semantic model.

Every loader (TMDL, model.bim, .pbit DataModelSchema, later XMLA/TOM) produces
these objects, so the analysis never depends on the on-disk format.

Each object keeps a ``SourceSpan`` (file + line range) so that the future
cleanup module can perform *surgical* edits on TMDL files instead of
re-serialising the whole model (which would lose comments/ordering).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class SourceSpan:
    file: str
    start_line: int  # 1-based, inclusive (includes leading /// description lines)
    end_line: int  # 1-based, inclusive (trailing blank lines excluded)

    def to_dict(self) -> dict:
        return {"file": self.file, "start_line": self.start_line, "end_line": self.end_line}


@dataclass
class Column:
    table: str
    name: str
    data_type: Optional[str] = None
    expression: Optional[str] = None  # DAX for calculated columns
    source_column: Optional[str] = None
    is_hidden: bool = False
    is_key: bool = False
    sort_by_column: Optional[str] = None
    summarize_by: Optional[str] = None
    display_folder: Optional[str] = None
    data_category: Optional[str] = None
    group_by_columns: list[str] = field(default_factory=list)  # relatedColumnDetails
    variation_hierarchy: Optional[tuple[str, str]] = None  # (table, hierarchy) of auto date/time
    variation_relationship: Optional[str] = None
    is_name_inferred: bool = False
    is_row_number: bool = False
    # aggregation column (alternateOf): (base table, base column or None for a COUNT of the table)
    alternate_of: Optional[tuple[str, Optional[str]]] = None
    span: Optional[SourceSpan] = None

    @property
    def is_calculated(self) -> bool:
        return self.expression is not None


@dataclass
class Measure:
    table: str
    name: str
    expression: str = ""
    format_string: Optional[str] = None
    format_string_expression: Optional[str] = None  # dynamic format string (DAX)
    detail_rows_expression: Optional[str] = None
    kpi_expressions: list[str] = field(default_factory=list)
    display_folder: Optional[str] = None
    description: Optional[str] = None
    is_hidden: bool = False
    origin: str = "model"  # "model" | "report" (report-level measures of thin reports)
    span: Optional[SourceSpan] = None


@dataclass
class HierarchyLevel:
    name: str
    column: str


@dataclass
class Hierarchy:
    table: str
    name: str
    levels: list[HierarchyLevel] = field(default_factory=list)
    is_hidden: bool = False
    span: Optional[SourceSpan] = None


@dataclass
class CalculationItem:
    table: str
    name: str
    expression: str = ""
    format_string_expression: Optional[str] = None
    ordinal: Optional[int] = None


@dataclass
class Partition:
    name: str
    kind: str  # m | calculated | entity | policyRange | query ...
    mode: Optional[str] = None  # import | directQuery | dual
    source: Optional[str] = None  # M or DAX text
    expression_source: Optional[str] = None  # entity / Direct Lake partition: shared expression it reads
    span: Optional[SourceSpan] = None


@dataclass
class Table:
    name: str
    columns: dict[str, Column] = field(default_factory=dict)
    measures: dict[str, Measure] = field(default_factory=dict)
    hierarchies: dict[str, Hierarchy] = field(default_factory=dict)
    partitions: list[Partition] = field(default_factory=list)
    calculation_items: dict[str, CalculationItem] = field(default_factory=dict)
    is_calculation_group: bool = False
    is_hidden: bool = False
    is_private: bool = False
    data_category: Optional[str] = None
    description: Optional[str] = None
    span: Optional[SourceSpan] = None

    @property
    def calculated_source(self) -> Optional[str]:
        """DAX expression of a calculated table (incl. field parameters)."""
        for p in self.partitions:
            if p.kind == "calculated" and p.source:
                return p.source
        return None

    @property
    def is_calculated(self) -> bool:
        return self.calculated_source is not None

    @property
    def is_auto_date_table(self) -> bool:
        return self.name.startswith(("LocalDateTable_", "DateTableTemplate_"))

    @property
    def is_field_parameter(self) -> bool:
        # Field parameters are calculated tables built with NAMEOF(...) whose
        # first column carries the "ParameterMetadata" extended property.
        return self.has_parameter_metadata or "NAMEOF" in (self.calculated_source or "").upper()

    has_parameter_metadata: bool = False
    # other M scripts evaluated for this table (incremental refresh: sourceExpression, pollingExpression)
    m_sources: list[str] = field(default_factory=list)


@dataclass
class Relationship:
    name: str
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    is_active: bool = True
    cross_filtering: str = "oneDirection"  # oneDirection | bothDirections | automatic
    from_cardinality: str = "many"
    to_cardinality: str = "one"
    security_filtering: Optional[str] = None
    span: Optional[SourceSpan] = None

    @property
    def is_many_to_many(self) -> bool:
        return self.from_cardinality == "many" and self.to_cardinality == "many"


@dataclass
class TablePermission:
    table: str
    filter_expression: Optional[str] = None
    metadata_permission: Optional[str] = None  # OLS: none | read
    column_permissions: dict[str, str] = field(default_factory=dict)  # OLS on columns


@dataclass
class Role:
    name: str
    model_permission: Optional[str] = None
    table_permissions: list[TablePermission] = field(default_factory=list)
    members: list[str] = field(default_factory=list)
    span: Optional[SourceSpan] = None


@dataclass
class Perspective:
    name: str
    tables: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # {table: {"columns": [...], "measures": [...], "hierarchies": [...]}}


@dataclass
class NamedExpression:
    """Shared Power Query expression / M parameter (expressions.tmdl)."""

    name: str
    kind: str = "m"
    expression: str = ""
    is_parameter: bool = False
    query_group: Optional[str] = None
    span: Optional[SourceSpan] = None


@dataclass
class DaxFunction:
    """DAX user-defined function (functions.tmdl)."""

    name: str
    expression: str = ""
    span: Optional[SourceSpan] = None


@dataclass
class SemanticModel:
    name: str = "Model"
    tables: dict[str, Table] = field(default_factory=dict)
    relationships: list[Relationship] = field(default_factory=list)
    roles: list[Role] = field(default_factory=list)
    perspectives: list[Perspective] = field(default_factory=list)
    expressions: dict[str, NamedExpression] = field(default_factory=dict)
    functions: dict[str, DaxFunction] = field(default_factory=dict)
    cultures: list[str] = field(default_factory=list)
    compatibility_level: Optional[int] = None
    discourage_implicit_measures: bool = False
    source_format: str = "unknown"  # tmdl | bim | pbit | live | vpax
    root_path: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    sizes: dict[str, int] = field(default_factory=dict)  # node id -> bytes (live / vpax only)
    cardinality: dict[str, int] = field(default_factory=dict)  # column id -> distinct values (vpax / pbix)

    # ---- lookup helpers (case-insensitive, like the engine) -----------------
    def find_table(self, name: str) -> Optional[Table]:
        t = self.tables.get(name)
        if t:
            return t
        low = name.lower()
        for k, v in self.tables.items():
            if k.lower() == low:
                return v
        return None

    def find_column(self, table: str, column: str) -> Optional[Column]:
        t = self.find_table(table)
        if not t:
            return None
        c = t.columns.get(column)
        if c:
            return c
        low = column.lower()
        return next((v for k, v in t.columns.items() if k.lower() == low), None)

    def find_measure(self, name: str, table: Optional[str] = None) -> Optional[Measure]:
        """Measures are unique model-wide; ``table`` is only a hint."""
        low = name.lower()
        tables = [self.find_table(table)] if table else []
        tables += list(self.tables.values())
        for t in tables:
            if not t:
                continue
            m = t.measures.get(name) or next(
                (v for k, v in t.measures.items() if k.lower() == low), None
            )
            if m:
                return m
        return None

    def find_hierarchy(self, table: str, name: str) -> Optional[Hierarchy]:
        t = self.find_table(table)
        if not t:
            return None
        low = name.lower()
        return next((v for k, v in t.hierarchies.items() if k.lower() == low), None)

    def all_measures(self):
        for t in self.tables.values():
            yield from t.measures.values()

    def all_columns(self):
        for t in self.tables.values():
            yield from t.columns.values()
