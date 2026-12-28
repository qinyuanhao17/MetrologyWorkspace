Feature: Refresh an established plot selection
  Metrology engineers should only repeat the draw command when the shape of the
  plot changes. A pure data change may redraw the established selection by
  itself, but a new box selection, or a changed wafer/parameter list, must not
  draw with the stale selection.

  # Automation: MatchingValueRefreshTests.test_large_automatic_refresh_yields_before_plotting_and_finishes_latest_values
  Scenario: Keep responding while an established large Workbook refreshes
    Given the engineer has analyzed a large Match Workbook and drawn its parameter plots
    When the engineer changes a measurement and then uses Undo and Redo
    Then input can be processed between analysis and plot updates
    And the completed curves match a fresh analysis of the latest source
    And each plotted observation retains its original Die identity

  Scenario: Change only the data behind an established Wafer Map selection
    Given the engineer has successfully drawn a Wafer Map selection
    When only the measurement data changes
    Then Wafer Map redraws the established selection automatically
    And no second draw command is required

  Scenario: Change the selected Wafer Map boxes after the first draw
    Given the engineer has successfully drawn a Wafer Map selection
    When the engineer changes the selected map boxes
    Then Wafer Map returns to the box selector
    And nothing is drawn until the engineer presses Draw selected

  Scenario: Add or remove a Wafer Map parameter after the first draw
    Given the engineer has successfully drawn a Wafer Map selection
    When the engineer adds or removes a parameter or measurement set
    Then Wafer Map returns to the box selector
    And the engineer selects the map boxes again and presses Draw selected

  Scenario: Change the selected Radius Plot boxes after the first draw
    Given the engineer has successfully drawn a Radius Plot selection
    When the engineer changes the selected plot boxes
    Then Radius Plot returns to the box selector
    And nothing is drawn until the engineer presses Draw selected

  Scenario: Add or remove a Radius Plot parameter after the first draw
    Given the engineer has successfully drawn a Radius Plot selection
    When the engineer adds or removes a parameter or measurement set
    Then Radius Plot returns to the box selector
    And the engineer selects the plot boxes again and presses Draw selected

  Scenario: Change only the data behind an established Radius Plot selection
    Given the engineer has successfully drawn a Radius Plot selection
    When only the measurement data changes
    Then Radius Plot redraws the established selection automatically
    And no second draw command is required

  Scenario: Reopen an established Wafer Map selection
    Given the engineer has successfully drawn a Wafer Map selection
    When the Wafer Map window or its saved Matching Workbook is reopened
    Then the last available map boxes are drawn automatically
    And no second draw command is required

  Scenario: Reopen an established Radius Plot selection
    Given the engineer has successfully drawn a Radius Plot selection
    When the Radius Plot window or its saved Matching Workbook is reopened
    Then the last available radius boxes are drawn automatically
    And no second draw command is required

  # Automation: WaferRenderBatchTests.test_changing_one_wafer_only_interpolates_that_wafer_and_refreshes_row_ids
  Scenario: Update one wafer in a shared-scale array
    Given a shared-scale array containing two wafers
    When one wafer changes and the source rows are reordered
    Then the unchanged wafer retains its surface and reflects the new shared colour limits
    And the point labels and links refer to the current Die and source row
