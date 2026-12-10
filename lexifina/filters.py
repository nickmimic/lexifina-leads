"""Filter specs shared by every CLI stage and the Streamlit panel.

Grammar:  key=value[;key=value]*
  values:  comma list, or true/false, or free text for q=
  keys:    fault_id fault_ids family kind basis severity corpus in_force featured
           has_screen_note history_status where q min_severity provision_id target_id

Example: --filter "in_force=true;corpus=usc,cfr;basis=proved,mechanical;has_screen_note=false"
"""
from __future__ import annotations

from dataclasses import dataclass, field

ALLOWED = {
    "fault_id", "fault_ids", "family", "kind", "basis", "severity", "corpus", "in_force",
    "featured", "has_screen_note", "history_status", "q", "provision_id", "target_id", "where",
}

_TRUE = {"true", "1", "yes", "t"}
_FALSE = {"false", "0", "no", "f"}


class FilterError(ValueError):
    pass


@dataclass
class FilterSpec:
    raw: str = ""
    parts: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def parse(cls, spec: str | None) -> FilterSpec:
        fs = cls(raw=spec or "")
        if not spec:
            return fs
        for chunk in spec.split(";"):
            chunk = chunk.strip()
            if not chunk:
                continue
            if "=" not in chunk:
                raise FilterError(f"filter term {chunk!r} is not key=value")
            k, _, v = chunk.partition("=")
            k = k.strip()
            if k not in ALLOWED:
                raise FilterError(f"unknown filter key {k!r}; allowed: {sorted(ALLOWED)}")
            fs.parts.setdefault(k, []).extend([x.strip() for x in v.split(",") if x.strip()])
        return fs

    def __bool__(self) -> bool:
        return bool(self.parts)


def _bools(values: list[str], key: str) -> list[int]:
    out = []
    for v in values:
        lv = v.lower()
        if lv in _TRUE:
            out.append(1)
        elif lv in _FALSE:
            out.append(0)
        else:
            raise FilterError(f"{key} expects true/false, got {v!r}")
    return out


def build_fault_where(spec: FilterSpec | str | None) -> tuple[str, list]:
    """Return (WHERE fragment, params) over `faults f` LEFT JOIN `fault_history h`."""
    if isinstance(spec, (str, type(None))):
        spec = FilterSpec.parse(spec)
    if not spec:
        return "1=1", []

    clauses: list[str] = []
    params: list = []

    def in_clause(col: str, values: list[str]) -> str:
        params.extend(values)
        return f"{col} IN ({','.join('?' * len(values))})"

    for key, values in spec.parts.items():
        if key == "fault_id" or key == "fault_ids":
            clauses.append(in_clause("f.id", values))
        elif key in ("family", "kind", "basis", "severity", "corpus"):
            clauses.append(in_clause(f"f.{key}", values))
        elif key == "in_force":
            vals = _bools(values, key)
            clauses.append(in_clause("f.in_force", [str(v) for v in vals]))
            params[-len(vals):] = vals
        elif key == "featured":
            vals = _bools(values, key)
            clauses.append(in_clause("f.featured", [str(v) for v in vals]))
            params[-len(vals):] = vals
        elif key == "has_screen_note":
            vals = _bools(values, key)
            for v in vals:
                clauses.append(
                    "(COALESCE(f.screen_note,'') <> '')" if v else "(COALESCE(f.screen_note,'') = '')"
                )
        elif key == "history_status":
            for v in values:
                if v == "null":
                    clauses.append("h.fault_id IS NULL")
                else:
                    clauses.append("h.history_status = ?")
                    params.append(v)
        elif key == "q":
            for v in values:
                clauses.append("(f.words LIKE ? OR f.explanation LIKE ? OR f.citation LIKE ?)")
                params.extend([f"%{v}%"] * 3)
        elif key in ("provision_id", "target_id"):
            clauses.append(in_clause(f"f.{key}", values))
        elif key == "where":
            clauses.append(in_clause("f.where_", values))

    return (" AND ".join(clauses) or "1=1"), params


def count_sql(where: str) -> str:
    return (
        "SELECT COUNT(*) AS n FROM faults f "
        "LEFT JOIN fault_history h ON h.fault_id = f.id "
        f"WHERE {where}"
    )


def select_sql(where: str, *, order: str = "f.id", limit: int = -1) -> str:
    return (
        "SELECT f.*, h.introduced_date, h.history_status, h.provision_path "
        "FROM faults f LEFT JOIN fault_history h ON h.fault_id = f.id "
        f"WHERE {where} ORDER BY {order} LIMIT {int(limit)}"
    )
