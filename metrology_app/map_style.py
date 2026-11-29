"""Serializable wafer-map option names, independent of plotting and Qt."""

MAP_STYLE_FIELDS = (
    "interpolation", "fill_style", "contour_levels", "contour_width", "contour_opacity",
    "contour_color", "palette_style", "point_color", "point_size", "point_opacity",
    "point_linewidth", "point_edge", "boundary_style", "grid", "statistics", "statistics_position",
)
MAP_PRESENTATION_FIELDS = set(MAP_STYLE_FIELDS) - {"interpolation"}
