Feature: Build a card matching workbook
  Metrology engineers need one reusable workflow for Reference and Raw Data
  so that daily matching no longer depends on rebuilding an Excel workbook.

  # Automation: WorkspaceGroupParityTests.test_new_workbook_uses_spectra_marks_without_replacing_saved_groups
  Scenario: New workbooks share the Spectra Viewer Mark choices
    When the engineer opens a fresh Match Workbook or chooses New Workbook
    Then Mark starts unchecked and offers POR, POR+ and POR- in that order
    And enabling Mark assigns POR to unassigned rows
    And existing workbooks retain their saved Mark definitions

  # Automation: StorageV2Tests.test_first_match_save_suggests_filename_with_editable_local_date_and_minute
  Scenario: Choose which timestamp parts appear in the Workbook name
    Given the Match Workbook naming dialog has a date and time
    When the engineer toggles the Date and Time checkboxes
    Then the file name preview includes only the selected timestamp parts

  Scenario: Collapse the Wafers panel
    When the engineer drags the Wafers divider to the far right
    Then the Wafers panel closes and the source tables stay visible
    When the engineer drags the divider left
    Then the Wafers panel opens again

  # Automation: MatchingWindowTests.test_draw_correlation_from_two_nonadjacent_raw_columns
  # and MatchingWindowTests.test_draw_correlation_from_reference_cell_range
  Scenario: Compare two parameters directly from the Workbook table
    Given the engineer selects two parameter columns in Raw Data or Reference
    When the engineer draws their correlation
    Then a plot opens with the left parameter on X and the right parameter on Y
    And the fit uses only selected rows with numeric values for both parameters

  # Automation: WorkspaceGroupParityTests.test_match_workbook_remembers_input_locks_and_protects_clipboard_paste
  Scenario: Protect input metadata when replacing Match Workbook measurements
    Given the engineer locks X in Reference and Wafer ID in Preview Raw Data
    When the engineer pastes replacement tables with the same row counts
    Then the locked values stay in their original cells and the measurements update
    And reopening the workbook restores the locks for Reference, Preview Raw and Final Raw independently

  Rule: Reference defines the parameters that can be matched

    Scenario: Review row order and select active Raw measurement sets
      Given the Reference and Raw tables contain different Wafer or Die order
      Then Match warns about the differing order and retains the original pairing
      And the Wafers panel lists measurement sets and Die choices from the active Raw Data
      When the engineer unchecks a measurement set or filters it out by record count
      Then its paired rows are excluded from matching and remain in the source tables
      And plotted Die labels use the selected Raw column

    # Automation: MatchingWindowTests.test_partial_data_selection_survives_reopen_and_wafer_row_height_refresh
    Scenario: Reopen a saved partial selection within one wafer
      Given a saved matching workbook has some unchecked records within one wafer
      When the engineer reopens the workbook and the wafer list is laid out
      Then the wafer remains partially checked
      And the same measurements participate in matching
      When the engineer disables the wafer and saves the workbook
      Then the wafer remains disabled after reopening the workbook
      And re-enabling it restores the original participation of its records

    # Automation: MatchingWindowTests.test_wafer_row_click_preserves_point_choices_and_blank_clears_highlight
    Scenario: Toggle an entire wafer while keeping its point choices
      Given Data Selection has some unchecked points on a wafer
      When the engineer unchecks that wafer in the Wafers list
      Then its points do not participate in the plots and appear unchecked in Data Selection
      When the engineer rechecks the wafer
      Then its prior point choices and partially checked indicator return
      When the engineer chooses Check All from the wafer's context menu
      Then all points on that wafer participate
      And another wafer's point choices stay the same
      When the engineer clicks a blank area in the Wafers list
      Then the row highlight clears

    # Automation: StageSelectionAndPointPrecisionTests.test_selection_survives_stage_specific_literal_id_representations
    Scenario: Keep point choices across equivalent Die Seq formats
      Given the same points have Die Seq values such as 1 in Preview and 1.0 in Final
      When the engineer unchecks a point and switches between stages
      Then the point stays unchecked and each source retains its Die Seq text

    Scenario: Locate a parameter's out-of-range Bias measurements
      Given an analyzed parameter has included source rows and millimetre coordinates
      When the engineer chooses Show Die Map in that parameter's mapping row
      Then finite absolute Bias values strictly greater than its limit appear as red points
      And other included points on the same wafers appear blue for context
      And Data selection excluded points remain visible in gray even when table rows are hidden
      And equality and missing Bias values are not counted as out of range
      And the map does not change Workbook participation
      When the engineer changes that parameter's Bias limit
      Then the open map reflects its new exceedances

    Scenario: Exclude an outlier without losing its measured position
      Given a mapped wafer has two outliers and normal points
      When the engineer unchecks one outlier in Data selection and applies
      Then that point remains at the same coordinates in gray
      And the remaining included outlier is red and included normal points are blue
      And the existing map, scatter item and axis ranges are retained
      And saved unopened spectra supply coordinate metadata without decoding sample payloads

    Scenario: Draw individual wafer results from the first matrix column
      Given the Single wafer matrix lists analyzed measurement sets
      Then Draw is the first column and Wafer remains adjustable in width
      When the engineer clicks Draw or presses Space in its cell
      Then only that measurement set's local plots change
      And the Draw header can uncheck all local plots

    Scenario: Preview two mapped parameters in one workbook
      Given a Reference table with CD_Bot Reference and SPA Reference
      And row-aligned Raw Data with CD_Bot and SPA
      When the engineer runs a Preview match
      Then one Card is reported for each mapped parameter
      And trend and bias data use the Card-adjusted values

    Scenario: Manually map a numeric Reference column without a suffix
      Given a Reference table with Wafer ID, Die Seq, PMISH, TEM, and BIAS
      And Raw Data whose matching parameter uses a different column name
      When the engineer chooses TEM and its corresponding Raw Data column
      Then Wafer ID and Die Seq are not offered as parameters
      And the engineer can run the analysis without renaming TEM

    Scenario: Final data is not carded a second time
      Given Raw Data already produced by the OCD software with a Card
      When the engineer runs a Final match
      Then trend and bias data use the supplied Raw Data directly

  Rule: A workbook can be reopened without copying the tables again

    Scenario: Reopen a saved matching workbook
      Given a completed matching workbook with multiple parameters
      And the engineer has resized the input, mapping, and result sections
      And the engineer has reordered the parameter cards
      When the engineer saves and reopens the WKB file
      Then the Reference table, Raw Data, mappings, and analysis settings are restored
      And the saved section layout is restored
      And the saved parameter order is restored

    Scenario: Keep saving to the current workbook path
      Given the engineer has saved or opened a Match Workbook
      When the engineer saves the workbook again
      Then the current WKB file is replaced without asking for another path
      And Save As can choose a different WKB file for later saves

    # Automation: MatchingWindowTests.test_raw_legend_menu_updates_existing_pmish_match_plots_and_reopens
    Scenario: Use PMISH as Reference and rename the Raw plot legend
      Given the engineer selects PMISH as the Match Type
      When the engineer runs analysis
      Then the legend distinguishes the Raw and Reference series
      When the engineer edits Raw Legend in the Analysis menu
      Then Trend, Group plots and Wafer Mean / Sigma use that label for Raw
      And reopening the saved Workbook restores the choice and label

    Scenario: Compare absolute and percentage bias in one review
      Given DP and EW have valid Reference and Raw Data mappings
      And both absolute and percentage bias are selected
      When the engineer runs a Preview match
      Then each Card result is shown beside its parameter mapping
      And DP and EW each have a separate plot card in vertical order
      And Match, Trend, absolute bias, and percentage bias use one unclipped horizontal row
      And all four plots fit the visible workbook without horizontal scrolling
      And each Match plot is 340 pixels wide
      And Trend and bias plots share the remaining width evenly
      And every primary plot is 330 pixels high
      And each Match plot has a reserved heading with its Raw Data column and fitted equation with R squared to the right
      And the reserved heading ends above the Match curve and data points
      And Trend labels the blue solid line PMISH and the orange solid line with the Match Type
      And Match labels PMISH horizontally and the Match Type vertically
      And Trend and Bias omit the redundant Wafer axis title
      And the three plot frames align with equal-weight edges
      And Bias reports nanometres and percentage points without scale multipliers
      And no parameter selector is required

    Scenario: Inspect a smaller region of a result plot
      Given a completed Match Workbook analysis has visible result plots
      When the engineer drags a selection box inside one plot
      Then that plot zooms to the selected region
      And every plot keeps a complete four-sided axis frame

    Scenario: Review single-wafer quality separately from parameter plots
      Given KLA or NOVA Raw Data contains Wafer ID, Lot ID, PAD Name, and Die Seq
      When the engineer runs the analysis
      Then All parameter plots and Single-wafer metrics are separate result tabs
      And single-wafer groups use the same identity rules as Wafer Map
      And changing Lot or PAD creates a separate multi-line wafer label

    Scenario: Highlight a poor fit
      Given a completed analysis contains fitted Card metrics
      When a Slope is outside 0.9 through 1.1 or R squared is below 0.9
      Then the affected value is shown with a red warning treatment
      And an explanation identifies the failed threshold

    Scenario: Reopen both selected bias views
      Given a completed matching workbook with both bias views selected
      When the engineer saves and reopens the WKB file
      Then absolute and percentage bias are both restored

  Rule: Repeated clipboard runs stay in one compact workspace

    Scenario: Undo a replaced input table
      Given Reference and Raw Data have already been pasted
      When the engineer replaces either input table and undoes the change
      Then the previous table is restored
      And its parameter mappings are restored with it

    Scenario: Keep mappings while Raw Data is temporarily missing
      Given Reference parameters have valid Raw Data mappings
      When the engineer clears the Raw Data table
      Then the Reference parameter mappings remain visible and selected
      And the engineer is prompted to paste Raw Data and fix missing columns

    Scenario: Select every Reference parameter for mapping
      Given the Reference table contains several parameter candidates
      When the engineer selects all mappings
      Then every parameter candidate is selected
      And any missing Raw Data column is clearly reported

    Scenario: Re-run automatically after the first manual analysis
      Given Reference and Raw Data are mapped in the Preview tab
      And the engineer has run the analysis once
      When the engineer edits Reference, Raw Data, or a parameter mapping
      Then the current data is analyzed automatically
      And the result remains in the same scrollable workspace
      And the engineer's resized section layout remains unchanged

    Scenario: Re-run after changing a Raw Data mapping
      Given the engineer has completed the first manual analysis
      When a mapped parameter is changed to another valid Raw Data column
      Then the analysis updates automatically
      And the engineer's section layout and parameter order remain unchanged

    Scenario: Run analysis keeps a manually resized workspace
      Given the engineer has dragged the input, mapping, and result boundaries
      When the engineer runs the analysis
      Then the two upper boundaries stay at the positions chosen by the engineer

    Scenario: Choose Preview or Final from the top mode tabs
      Given a completed Preview analysis with a resized workspace
      When the engineer selects the Final tab
      Then Final is used as the result mode
      And the Reference, mappings, results, and section layout remain available
      And Final has its own Raw Data input instead of reusing Preview Raw Data
      And only the Final Wafer Map, Radius, and Dynamic actions are shown at the top right

    Scenario: Choose whether Trend displays Card-adjusted values
      Given a completed match contains Raw Data and a fitted Card
      When the engineer changes the Card choice on a Trend plot
      Then PMISH changes between the original Raw Data and Card-adjusted values
      And the Reference comparison remains visible

    Scenario: Keep one parameter at the top of the result area
      Given exactly one mapped parameter has been analyzed
      When the engineer reviews All parameter plots
      Then the parameter plot card starts at the top without an empty gap

    Scenario: Reorder parameter cards for review
      Given several mapped parameters have been analyzed
      When the engineer drags one parameter card above another
      Then all parameter results follow the chosen order
      And the chosen order is kept when the workbook is reopened

    Scenario: Use the compact workbook menu
      Given the Match Workbook is open
      Then file actions, Match Type, and Bias choices are available from the menu bar
      And no duplicate workbook heading or settings panel consumes the workspace

    Scenario: Reopen a recently used workbook
      Given matching-analysis.wkb was opened successfully
      When the engineer returns to Match Workbook later
      Then matching-analysis.wkb is available from the recent workbook list
      And choosing it opens that workbook directly

    Scenario: Locate the current workbook on disk
      Given matching-analysis.wkb is the current saved workbook
      When the engineer asks to reveal the workbook
      Then the operating system opens its folder with matching-analysis.wkb selected

    Scenario: Compare workbook Reference and Raw Data correlations
      Given a Match Workbook has mapped Reference and Raw Data parameters
      When the engineer opens Correlation and Trend from the active mode
      Then the standard Correlation and Trend workspace opens with separate Ref Data and Raw Data tabs
      And each data tab has its own wafer and parameter choices
      And each wafer choice shows the real measurement identity instead of the data source name
      And Raw Data keeps all original columns
      And Reference measurement identity is aligned row by row from Raw Data
      And correlations are fitted only within their own source table
      And all Reference plots precede all Raw Data plots
      And Reference plots are orange while Raw Data plots are blue
      And Trend uses the same Reference-first source order and colours

    Scenario: Reopen drawn Correlation and Trend without selecting again
      Given Preview Correlation and Trend has independent Ref and Raw choices
      And the engineer has drawn selected Correlation fits and Trend curves once
      When the analysis window or its saved WKB is closed and reopened
      Then the surviving sidebar choices and selected plot boxes are restored
      And Correlation and Trend redraw automatically
      And Final keeps a separate selection state from Preview

    Scenario: Repair duplicate headers in every editable data table
      Given an editable Reference or Raw Data table has duplicate row-1 names
      When the engineer uses Auto rename in the visible warning
      Then only the repeated headers receive unique numeric suffixes
      And the measurement rows remain unchanged

    Scenario: Show explanatory guidance only when requested
      Given a workspace section has explanatory guidance
      When the engineer views the workspace
      Then the section title is shown without a persistent annotation row
      And hovering the section title shows the same guidance
      And data status, warnings, errors, and empty-state feedback remain visible

    Scenario: Keep dialogs free of usage explanations
      Given a grouped workbook is open
      When the engineer opens Group settings, Manage groups, or Data selection
      Then the dialog shows its controls without explanatory paragraphs
      But row counts, warnings, and validation messages remain visible

    Scenario: Stack several column filters in Data selection
      Given the Data selection dialog is open
      When the engineer adds two conditions to one filter row and joins them with OR
      And adds a second row joined to the first with AND
      Then the visible rows follow (row one) AND (row two)
      And the status reports the full boolean expression
      When the engineer removes one condition
      Then the remaining rows keep their connectors
      And Clear filters removes every filter

  Rule: Match rows and FullMap rows have separate responsibilities

    Scenario: Reopen an edited KLA or NOVA map from the workbook
      Given a KLA or NOVA workbook whose Map starts from matching Raw Data
      When the engineer edits the Map table and saves the WKB file
      Then reopening the WKB restores the edited Map table exactly
      And no separate Map file is required

    Scenario: Keep TEM Map data separate from matching Raw Data
      Given a TEM workbook has matching Raw Data but no Map table
      When the engineer opens the wafer workspace
      Then the Map table is empty instead of copying matching Raw Data
      And Map data entered later is restored from the saved WKB file

    Scenario: Apply a TEM Card to a later Preview FullMap
      Given a Card fitted from a small TEM match
      And a separate Preview FullMap with wafer coordinates
      When the engineer opens the Preview wafer workspace
      Then the fitted Card is applied to every mapped FullMap parameter
      And the wafer identifiers and coordinates are preserved

    Scenario: Restore Map and Dynamic choices after restarting the workbook
      Given Preview Map has only CD_Bot selected
      And Preview Dynamic has only SPA selected
      When the Matching Workbook is saved, closed, and reopened
      Then Preview Map still has only CD_Bot selected
      And Preview Dynamic still has only SPA selected

    Scenario: Open Final FullMap without applying Card again
      Given Final Raw Data already produced by the OCD software with a Card
      When the engineer opens the Final wafer workspace
      Then the Final parameter values are used directly
      And the existing Wafer Map and Radius Plot workspace is reused

    Scenario: Reopen Preview and Final Dynamic data independently
      Given Preview and Final have different Dynamic tables
      When the engineer saves and reopens the WKB file
      Then the Preview Dynamic table is restored exactly
      And the Final Dynamic table is restored exactly

    Scenario: Reopen a stage workspace without selecting parameters again
      Given parameters are selected in a Preview Dynamic or Wafer Map workspace
      When the engineer closes and reopens that Preview workspace
      Then parameters still present in its data remain selected
      And the corresponding analysis refreshes immediately

    Scenario: Close a workbook-managed workspace without discarding edits
      Given a Wafer Map or Dynamic workspace was opened from a saved Match Workbook
      And its table has been edited
      When the engineer closes that workspace
      Then no discard-edits confirmation is shown
      And the edited table is saved into the current WKB file
      But an independently opened workspace still confirms before discarding edits

    Scenario: Close a Match Workbook with its analysis workspaces
      Given Wafer Map, Dynamic, and Correlation are open from a saved Match Workbook
      And the Map and Dynamic tables contain current edits
      When the engineer closes the Match Workbook
      Then the current Map and Dynamic tables are saved into that WKB file
      And all three analysis workspaces close with the Match Workbook

    Scenario: Follow workbook edits in KLA and NOVA
      Given KLA or NOVA is selected and its Wafer Map and Correlation windows are open
      When the engineer edits the Raw Data in the Match Workbook
      Then the Wafer Map and Correlation windows show the updated data
      But a window whose table the engineer edited keeps that edit

    Scenario: Keep the Dynamic table independent
      Given a Dynamic window was opened from a Match Workbook
      When the engineer edits the Raw Data in that workbook
      Then the Dynamic table keeps the values it was opened with
      And the engineer's own Dynamic edits are saved with the WKB

    Scenario: Choose whether a workspace applies the parameter Cards
      Given a Wafer Map or Dynamic window was opened from a Match Workbook
      Then its Data tab shows the values as they were loaded
      And a Card option is available but not ticked
      When the engineer ticks Card
      Then the mapped parameters are plotted and analysed with slope × value + intercept
      But the table itself keeps the loaded values
      When the engineer clears Card
      Then the plots return to the loaded values

    Scenario: Keep TEM tables independent and single
      Given TEM is selected
      When the engineer opens the Wafer Map, Dynamic and Correlation windows
      Then all three stay open
      And pressing one of those buttons again reuses its own window
      And the Correlation and Trend window follows Raw Data edits
      But the TEM Wafer Map table is never overwritten from Raw Data

    Scenario: Show TEM single-wafer and grouped results
      Given TEM is selected with valid measurement identities
      When the engineer runs the matching analysis
      Then Single-Wafer metrics shows the TEM measurement fits
      And enabling Head or Mark grouping shows Group plots for TEM

    # Automation: MatchWaferStatisticsTests.test_single_wafer_metrics_plots_have_draggable_saved_layout.
    Scenario: Arrange Single-Wafer metric plots
      Given Single-Wafer metrics displays the R² and Slope plots
      When the engineer drags a plot's title to another edge
      Then the plots remain inside the parameter card and may stack or reorder
      When the engineer drags the gap between plots
      Then the plot sizes change without recreating curves or row mapping
      And the accepted plot arrangement is saved with the Match Workbook

    # Automation: MatchWaferStatisticsTests.test_single_wafer_matrix_divider_starts_at_three_fifths_and_can_move.
    Scenario: Resize the Single-Wafer matrix beside its plots
      Given Single-Wafer metrics displays the matrix and plots in a wide window
      Then the matrix takes about three fifths of the available width by default
      When the engineer drags the divider between the matrix and the plots
      Then the two panes resize together

    # Automation: MatchingWindowTests.test_single_wafer_matrix_follows_applied_group_order_and_keeps_draw_with_wafer.
    Scenario: Arrange the Single-Wafer matrix by the applied groups
      Given wafers from different groups are interleaved in Raw Data
      When the engineer applies a group order
      Then the matrix follows that group order and the Raw Data wafer order within each group
      And the R² and Slope plots use the resulting matrix row numbers
      And Draw stays checked for the same measurement sets
      When the engineer disables grouping
      Then the matrix shows measurement sets in order of first appearance in the participating Raw Data

  Rule: A grouped trend reads in one clear order

    Scenario: Read a grouped trend in the original row order
      Given a grouped workbook whose Lot ID varies inside each wafer
      When the engineer chooses Original row order and draws the trend
      Then the curves keep the original input row order
      And the thin dashed lines mark wafer boundaries only

    Scenario: Choose the trend order without the removed table order
      Given a grouped workbook is open
      Then Trend order offers Group → wafer → Die Seq and Original row order
      And a workbook saved with the removed Current table order reopens as Original row order

    # WorkspaceGroupParityTests.test_load_testflag_from_spectra_info_in_every_group_dialog
    Scenario: Load TestFlags from a Spectra Info CSV in Group settings
      Given an exported With Test Flag report has its rows in a different order
      When the engineer selects Load TestFlag inside Set Test Flag in Match, Spectra Viewer, Correlation or Wafer Map
      And confirms the changes with Apply in Set Test Flag
      Then Group settings uses the Spectra Info matching rules for available identifiers and full timestamps
      And only matching measurement rows receive the imported flags as one undoable edit
      And extra measurement columns and unmatched Group rows remain unchanged
      And extra CSV rows or missing Group rows prompt for confirmation with coverage and ignored counts
      And cancelling leaves the draft and undo history unchanged
      And zero matches, duplicate or ambiguous matches or invalid matched flags prevent the import

    Scenario: Paste one TestFlag column into filtered rows
      Given Group settings shows source rows 1, 3, 4 and 6 with TestFlag 0
      When the engineer selects the second visible TestFlag cell and presses Ctrl+V with 1, -1 and 1 on separate lines
      Then only source rows 3, 4 and 6 receive those values in order
      And the pasted TestFlag cells that remain visible are selected just like a Raw Data paste
      And Ctrl+Z undoes the entire paste and Ctrl+Y or Ctrl+Shift+Z restores it
      And a subsequent paste with blank cells, invalid flags, multiple columns or too many rows is rejected without changes

    Scenario: Edit TestFlags with keyboard shortcuts
      Given the engineer has selected TestFlag cells in Group settings
      Then copying selected cells includes only their values even when all rows are selected
      And clicking the TestFlag column header before copying includes the column name
      When the engineer presses Ctrl+C the values can be pasted back with Ctrl+V
      Then Ctrl+X copies and resets the selected flags to 0
      And Delete and Backspace reset them to 0 without changing the clipboard

    Scenario: Classify every wafer with at most one freely named Mark
      Given a workbook with TestFlag values
      When the engineer opens Marks…
      Then the first Mark catches wafers without an explicit assignment and is marked with ✓
      And the engineer can add Marks and rename any Mark without fixed dropdown values
      When the engineer assigns a measurement set to another Mark
      Then that wafer carries exactly one Mark
      When the engineer deletes that Mark
      Then its wafers return to the first Mark
      And the Order table and plots use the surviving Mark name

    Scenario: Group by Mark when no TestFlag was entered
      Given a workbook whose Order table has no TestFlag values
      When the engineer enables Mark and applies the group settings
      Then the groups follow the Mark classification alone
      And the group names are the Mark names
      When the engineer also disables Mark
      Then the workbook has no groups

  Rule: Source edits preserve participation

    # MatchWaferStatisticsTests.test_expand_wafers_spaces_all_statistics_plots_and_restores_compact_layout
    Scenario: Expand grouped wafer statistics
      Given Wafer Mean / Sigma shows 89 wafers under two Group captions
      When the engineer enables Expand Wafers
      Then paired bars have room without overlapping adjacent wafers
      And the extra pixel setting widens each wafer position across all four scrollable plots
      And switching to lines keeps the plots expanded
      And disabling expansion restores the compact layout

    # Executed by MatchWaferStatisticsTests.
    Scenario: Review Wafer Mean, Sigma and Bias in the Match Workbook
      Given the engineer checks one or more Parameter mappings
      When the engineer opens the Wafer Mean / Sigma result tab
      Then the page draws only checked parameters
      And each parameter defaults to a 2 x 2 plot layout
      And the top row shows Wafer Mean and Wafer Sigma
      And the bottom row shows Wafer Mean Bias and Wafer Sigma Bias
      And Mean Bias compares Raw and Reference means
      And Sigma Bias compares Raw and Reference sample sigma
      And every plot labels each statistic with its Single-Wafer matrix row number
      And Wafer identity and Group captions appear below the numbered ticks
      And those Wafer captions follow the Plot labels → Trend PAD and Lot ID switches
      And no duplicate Wafer axis title is shown
      And dashed Group boundaries cover only the plot data area without overshoot or truncation
      And both Bias plots keep zero centred with equal positive and negative Y limits
      And each plot has the same draggable dock title, reorder target and resizable gaps as All parameter plots
      And the accepted arrangement is saved with the Match Workbook
      And Mean and Sigma use the current Reference and Raw measurement rows
      And Bias uses the current Match Bias values

    # Automation: MatchWaferStatisticsTests.test_correlation_child_shows_and_draws_wafer_statistics_without_reference.
    Scenario: Review Wafer Mean and Sigma in a Correlation and Trend child window
      Given the engineer opens Correlation and Trend from a Match Workbook with Raw Data
      When the engineer selects a Raw Data parameter in Wafer Mean / Sigma
      Then the child window draws its Wafer Mean and Wafer Sigma even if Ref Data is empty

    # Automation: MatchWaferStatisticsTests.test_grouped_statistics_only_show_wafer_captions_for_checked_groups.
    Scenario: Control Wafer captions by group on the statistics plots
      Given Wafer Mean / Sigma shows multiple groups
      When the engineer enables Show Wafer for one group in Manage Groups
      Then only that group shows Wafer captions and the group names stay visible

    # Automation: MatchingWindowTests.test_manage_groups_adds_editable_rows_and_loads_their_checkbox_members.
    Scenario: Clear row highlights in Manage Groups
      Given a row is highlighted in each of the Base Groups and Combined Groups lists
      When the engineer clicks a blank area of either list or the dialog
      Then both row highlights clear
      And the membership and Show Wafer checkboxes retain their values

    # Automation: MatchWaferStatisticsTests.test_statistics_follow_trend_order_and_label_single_wafer_matrix_rows.
    Scenario: Read Wafer statistics in the same group and wafer order as Trend
      Given Raw Data interleaves wafers from different groups and Trend is ordered by group
      When the engineer views Bars or Line with Markers in Wafer Mean / Sigma
      Then the statistics follow the Trend order and show dividers only at group transitions
      And the axis labels show the corresponding Single-Wafer matrix row numbers
      And Line with Markers remains selected when the engineer saves and reopens the workbook

    Scenario: Use white plotting surfaces in Match Workbook
      Given the Match Workbook uses either the light or dark application theme
      When All parameter plots, Single-Wafer metrics, Group plots or Wafer Mean / Sigma are drawn
      Then every plot data area uses a white background
      And axes, titles, legends and controls remain dark and readable

    # Executed by WorkbookCopyDataTests.test_child_without_copied_workbook_data_defaults_to_full_data_and_no_wkb_groups.
    Scenario: Keep a non-copied child independent of Workbook selection and Groups
      Given the Match Workbook has an applied Data selection and Groups
      When the engineer opens a child without Copy WKB Data
      Then the child uses Full data rather than the Workbook Data selection
      And the child does not follow Workbook Groups by default
      And pasting manual child data does not reattach either Workbook setting
      When the engineer explicitly enables Use WKB Group settings
      Then that child may follow the Workbook Groups without copying source data

    # Executed by WorkbookCopyDataTests.test_child_test_flag_detaches_groups_without_mutating_parent and CorrelationGroupOptionsTests.test_workbook_child_can_detach_groups_and_labels_without_changing_its_parent.
    Scenario: Edit Groups locally inside a child analysis
      Given a child analysis currently follows Workbook Group settings
      When the engineer sets a TestFlag or edits managed Groups in that child
      Then the child immediately clears Use WKB Group settings
      And the child source table and local Group plan use the edited TestFlag or Group definition
      And the parent Match Workbook keeps its original TestFlags and Group settings
      And Group settings, Manage groups, Plot labels and local Group changes continue to work in the child

    # Executed by tests.test_performance_regressions.WorkbookPerformanceTests.
    Scenario: Keep excluded source rows when classification is disabled
      Given Head groups and Mark are disabled
      And Data selection excludes records in the middle and at the end of Raw Data
      When the engineer clears the cells of either excluded record
      Then the source row count and participation identities are unchanged
      And the record remains excluded from analysis
      When the engineer undoes the clear
      Then the original values and exclusions are restored
      When the engineer clears both excluded records before undoing either clear
      Then each record retains its distinct participation identity
      And both records remain excluded without disabling the analysis

    Scenario: Reopen a source table with an empty final record
      Given the final Raw Data record has been cleared but not deleted
      And Data selection excludes that record
      When the engineer saves and reopens the workbook
      Then the empty record retains its position in Raw Data
      And it remains excluded from analysis

  Rule: Approved results can leave the workbook

    # Executed by test_export_immediately_after_edit_uses_current_data_and_card.
    Scenario: Export immediately after editing Raw Data
      Given a completed analysis with a fitted Card
      When the engineer edits Raw Data and exports before the queued analysis runs
      Then the exported source values and Summary use the same current revision
      And the analysis keeps the applied Group settings

    Scenario: Export a customer-facing result
      Given a completed Preview or Final analysis
      When the engineer exports the result
      Then the workbook contains Summary, Reference, Raw Data, and result sheets
      And each analysis plot is saved as a separate image file

  Rule: Large sources retain their analysis and editing behavior

    # Executed by test_correlation_checkbox_changes_keep_exact_sources_and_are_prompt.
    Scenario: Change independent Correlation source choices
      Given 6000 paired records split across 600 wafers and three parameters
      When the engineer unchecks and checks a Raw Data wafer or parameter
      Then the Reference choices remain selected independently
      And every remaining grouped row and available plot box belongs to the selected source
      And plotting still waits for Draw selected

    # Executed by test_saved_correlation_restores_complete_grouped_plots_promptly.
    Scenario: Restore a previously drawn grouped Correlation workspace
      Given a saved Correlation workspace with 6000 records and drawn Correlation and Trend plots
      When the engineer restores that workspace over Workbook-derived source tables
      Then the source tables and Group keys are restored before the saved plots are drawn
      And the selected boxes, active tab and fitted values are retained

    # Executed by test_hidden_group_plots_show_latest_replacement_and_undo_without_blocking_edit.
    Scenario: Review Groups after consecutive source updates
      Given a grouped workbook with 6000 Raw Data records
      And the engineer is reviewing All parameter plots
      When the engineer replaces Raw Data three times
      Then the analysis uses the most recent source values
      And opening Group plots displays every Group using those values
      When the engineer undoes the last replacement
      Then the Group plots and exported image use the restored values

    # Executed by test_performance_regressions: grouped Trend and measurement spans.
    Scenario: Plot a wide source with many wafers
      Given 9000 Raw Data records with 33 columns and ordered wafer measurements
      When the engineer runs a grouped analysis
      Then the Trend retains all expected Reference values and Die Seq labels
      And measurement spans retain their stable Die Seq order

    # Executed by test_large_plot_selection_preserves_disabled_cells_and_exact_choices_promptly.
    Scenario: Restore exact plot choices in a large selection
      Given 16000 plot choices with some choices unavailable for their source
      When the engineer restores three exact choices and then clears the choices
      Then unavailable choices remain unselected
      And no plot choices remain selected

    # Executed by managed dirty/Undo and post-load responsiveness probes.
    Scenario: Edit a Correlation source after initialization
      Given a Correlation analysis with 6000 source records
      When the engineer updates a Raw Data value after opening the analysis
      Then the updated value reaches the Trend data
      And undoing the update restores the accepted source values
      And parent-owned axis settings do not become child-local edits
