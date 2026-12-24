"""One layer. Each picture contains independent parameter sequences."""

from dataclasses import dataclass, field
from math import isfinite
from statistics import mean, median, stdev
from random import Random


STATS = (
    "Mean",
    "PosError",
    "NegError",
    "Count",
    "Picture Count",
    "Min",
    "Max",
    "Range",
    "STD",
    "3 Sigma",
    "Median",
)


def number(text):
    if not text.strip():
        return None
    value = float(text)
    if not isfinite(value):
        raise ValueError("Enter a finite number.")
    return value


def included(cells):
    return [number(cell[0]) for cell in cells if cell and cell[0].strip() and not cell[1]]


def recorded(cells):
    """Count recorded values, including excluded values, for deletion prompts."""
    return sum(1 for cell in cells if cell and cell[0].strip())


def trim_unavailable(row):
    while row and row[-1] is None:
        row.pop()


def statistics(rows):
    groups = [included(row) for row in rows]
    values = [value for group in groups for value in group]
    result = dict.fromkeys(STATS)
    result["Count"] = len(values)
    result["Picture Count"] = sum(bool(group) for group in groups)
    if values:
        m, lo, hi = mean(values), min(values), max(values)
        result.update(
            Mean=m, PosError=hi - m, NegError=m - lo, Min=lo, Max=hi, Range=hi - lo, Median=median(values)
        )
    if len(values) > 1:
        result["STD"] = stdev(values)
        result["3 Sigma"] = 3 * result["STD"]
    return result


@dataclass
class Layer:
    # Ordered dictionaries keep site IDs (including coordinates) as entered.
    parameters: dict = field(default_factory=dict)
    wafers: dict = field(default_factory=dict)
    demo: bool = False

    @classmethod
    def from_data(cls, raw):
        """Validate the same nested reading structure for standalone and embedded layers."""
        if not isinstance(raw, dict) or not {"parameters", "wafers"} <= raw.keys():
            raise ValueError
        layer = cls(**raw)
        if not isinstance(layer.parameters, dict) or not isinstance(layer.wafers, dict):
            raise ValueError
        for p, count in layer.parameters.items():
            if not p.strip() or type(count) != int or not 1 <= count <= 999:
                raise ValueError
        for w, s, pics in layer.sites():
            if not w or not s or not isinstance(pics, list):
                raise ValueError
            for pic in pics:
                if pic.keys() != layer.parameters.keys():
                    raise ValueError
                for row in pic.values():
                    if not isinstance(row, list):
                        raise ValueError
                    if row and row[-1] is None:
                        raise ValueError
                    for cell in row:
                        if cell is None:
                            continue
                        if not isinstance(cell, list) or len(cell) != 2 or type(cell[1]) != bool:
                            raise ValueError
                        number(cell[0])
        return layer

    def sites(self):
        for wafer, sites in self.wafers.items():
            for site, pictures in sites.items():
                yield wafer, site, pictures

    def add_picture(self, pictures):
        pictures.append({p: [["", False] for _ in range(count)] for p, count in self.parameters.items()})

    def copy_structure(self):
        """Copy only containers. Cell edits in undo history reference the original cell lists."""
        return Layer(
            self.parameters.copy(),
            {
                w: {
                    s: [{p: row.copy() for p, row in pic.items()} for pic in pics]
                    for s, pics in sites.items()
                }
                for w, sites in self.wafers.items()
            },
            self.demo,
        )

    def set_parameters(self, parameters, originals=None):
        if originals is None:
            originals = {p: p for p in parameters}
        for _, _, pics in self.sites():
            for pic in pics:
                previous = pic.copy()
                pic.clear()
                for p, count in parameters.items():
                    old = originals.get(p)
                    row = pic[p] = previous.get(old, [])
                    if old in previous and self.parameters[old] == count:
                        continue
                    row.extend([["", False] for _ in range(count - len(row))])
                    if count < self.parameters.get(old, count) and not recorded(row[count:]):
                        del row[count:]
                    trim_unavailable(row)
        self.parameters = parameters

    def move(self, key, destination):
        wafer, site = key
        group = self.wafers if site is None else self.wafers[wafer]
        names = list(group)
        current = names.index(wafer if site is None else site)
        if destination == current or destination not in range(len(names)):
            return False
        names.insert(destination, names.pop(current))
        for name in names:
            group[name] = group.pop(name)
        return True

    def delete_node(self, key):
        wafer, site = key
        if site is None:
            del self.wafers[wafer]
        else:
            del self.wafers[wafer][site]

    def insert_columns(self, k, j=None):
        """An insertion is at the same picture/measurement index in every site."""
        for _, _, pics in self.sites():
            while len(pics) < k:
                pics.append({p: [] for p in self.parameters})
            if j is None:
                pics.insert(k, {p: [["", False], ["", False]] for p in self.parameters})
            else:
                if len(pics) == k:
                    pics.append({p: [] for p in self.parameters})
                for row in pics[k].values():
                    # Preserve gray gaps on short rows. Only the inserted column is editable.
                    row.extend([None] * (j - len(row)))
                    row.insert(j, ["", False])

    def delete_columns(self, k, j=None):
        for _, _, pics in self.sites():
            if k >= len(pics):
                continue
            if j is None:
                pics.pop(k)
            else:
                for row in pics[k].values():
                    if j < len(row):
                        row.pop(j)
                        trim_unavailable(row)
        self.compact_pictures()

    def compact_pictures(self):
        """Remove a picture index only when it has no columns anywhere."""
        groups = [pics for _, _, pics in self.sites()]
        used = {k for pics in groups for k, pic in enumerate(pics) if any(pic.values())}
        for pics in groups:
            pics[:] = [pic for k, pic in enumerate(pics) if k in used]

    @classmethod
    def example(cls):
        layer = cls({"THK": 4, "HIGH": 3, "Top CD": 3, "Bottom CD": 3}, demo=True)
        rng = Random(24)
        for i, sites in enumerate([["30", "33", "35"], ["30", "33", "35", "(5,0)"]]):
            group = layer.wafers[f"XLM001#0{i+1}"] = {}
            for j, site in enumerate(sites):
                pictures = group[site] = []
                for k in range(2 if j == 1 else 3):
                    layer.add_picture(pictures)
                    for n, (param, cells) in enumerate(pictures[-1].items()):
                        center = (5.2, 30.1, 12.3, 14.2)[n] + i * 0.17 + (0, 0.21, -0.08, 0.15)[j] * (-1) ** n
                        for cell in cells[: len(cells) - int(k == 1)]:
                            cell[0] = f"{rng.gauss(center, .08 + n*.03):.2f}"
        return layer
