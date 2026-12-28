Feature: Choose how interactive charts are drawn
  # Automation: InstallerPackagingTests.test_setup_applies_chart_choice_without_changing_other_preferences
  Scenario: Choose chart rendering during Windows Setup
    Given I am installing or upgrading Metrology Workspace
    When I select GPU acceleration or CPU rendering in Setup
    Then the next launch uses my choice without asking again
    And the theme, recent workbooks and other settings are preserved

  # Automation: GpuRenderingTests.test_shell_save_updates_open_and_new_plots_cancel_does_nothing
  Scenario: Save a change to GPU acceleration in Settings
    Given a chart is open with GPU acceleration off
    When I enable GPU acceleration and save
    Then the open chart and new charts use the saved choice on supported hardware
    And cancelling a later edit leaves the saved choice unchanged

  # Automation: GpuRenderingTests.test_open_plots_keep_mouse_keyboard_and_axis_controls_on_each_switch
  Scenario: Keep interacting with a chart after changing rendering mode
    Given I have a spectrum and an analysis chart open
    When I switch GPU acceleration on and back off
    Then the spectrum shortcut, axis editing, box selection and control-drag zoom work in both modes

  # Automation: GpuRenderingTests.test_viewport_that_fails_on_first_show_falls_back_without_changing_preference
  Scenario: A chart cannot start GPU rendering
    Given GPU acceleration is enabled
    When a new chart fails to initialize its graphics surface
    Then the chart uses standard rendering and my saved choice is preserved

  # Automation: GpuRenderingTests.test_sheet_preview_uses_one_viewport_without_nested_opengl_widgets
  Scenario: Preview a workbook sheet with GPU acceleration
    Given a report contains a trend series with a legend
    When I preview the sheet
    Then the series remains visible and the legend sits above the axes

  # Automation: GpuRenderingTests.test_scrolling_repaints_deferred_plot_and_copy_includes_offscreen_rows
  Scenario: Inspect a chart below the visible area
    Given a chart page extends beyond the window
    When I copy the full chart page and scroll to the last row
    Then the last chart is present in the copy and visible after scrolling

  # Automation: WaferRenderBatchTests.test_palette_only_changes_reuse_panels_and_opacity_reuses_pixels
  Scenario: Recolour an existing wafer grid
    Given a wafer grid is already drawn
    When I change its palette and opacity
    Then the colour values match the export palette and the updated grid is available for copying

  # Automation: CorrelationRenderBatchTests.test_cached_filter_restores_final_panel_size_without_intermediate_layout
  Scenario: Return to cached correlations
    Given the filtered charts and the full grid have the same available width
    When I return to all parameters
    Then each reused plot keeps its final width during the switch
    And resizing the window still resizes the plots

  # Automation: SpectraImportTests.test_append_keeps_only_current_samples_and_skips_duplicate_compression
  Scenario: Append a folder containing existing and updated spectra
    Given an embedded viewer has already imported the folder
    When I append it again after one spectrum changes
    Then only the changed spectrum needs fresh compression
    And deleting a spectrum removes its cached sample record from the active viewer

  # Automation: SpectraViewerTreeTests.test_large_selection_paints_in_cancellable_steps
  # Automation: SpectraViewerTreeTests.test_shared_wavelengths_respect_metric_gaps_and_source_order
  Scenario: Check all spectra and inspect one metric
    Given several metrics use the same wavelengths with different missing measurements
    When I check all spectra and zoom into a single metric
    Then its missing measurements stay at their original wavelengths
    And the other metrics keep their own ranges and sample order

  # Automation: SpectraViewerTreeTests.test_uncheck_releases_retired_buffers_before_garbage_collection
  Scenario: Release retired plots when clearing the spectra selection
    Given spectra from multiple wafers are displayed
    When I uncheck all spectra and check them again
    Then the discarded curves no longer hold sample buffers
    And all originally loaded spectra are available again

  # Automation: GpuRenderingTests.test_die_batch_refresh_preserves_highlight_and_selection
  Scenario: Update checked dies together
    Given a selected die is highlighted
    When I uncheck all dies
    Then the same die remains highlighted and selected
    And every die shows the unchecked state

  # Automation: MatchWaferStatisticsTests.test_returning_to_statistics_keeps_plots_until_new_result
  Scenario: Revisit the same wafer statistics
    Given I have viewed the wafer statistics of a completed analysis
    When I return to the tab and rename the raw legend
    Then the statistics are reused until a new analysis result is published
