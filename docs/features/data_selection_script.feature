Feature: Share source participation between analysis windows
  Engineers can reuse their selection without changing source measurements.

  Rule: Data selection offers TestFlag and undoable participation changes

    # Automation: SelectionScriptTests.test_data_selection_shows_raw_keys_then_reference_then_other_raw_columns
    Scenario: Identify the wafer and die before comparing measurements
      When the engineer opens Data selection
      Then Use is followed by the available Raw Data Wafer ID, Lot ID, PAD Name, Die Seq, Field X and Field Y
      And Reference columns precede remaining Raw Data columns with Order columns last
      And there is no Source row column
      And clearing a sort restores the original row order

    # Automation: SelectionScriptTests.test_spectra_data_selection_can_filter_by_the_assigned_test_flag
    Scenario: Filter Spectra Viewer participation by TestFlag
      Given spectra have assigned TestFlag values
      When the engineer filters Data selection on TestFlag
      Then the visible rows are the spectra with those assigned values

    # Automation: SelectionScriptTests.test_data_selection_undo_redo_uses_source_ids_and_one_batch_per_click
    Scenario: Undo and redo participation edits before applying them
      Given the engineer has changed individual or visible rows in Data selection
      When the engineer clicks Undo or Redo
      Then the checkboxes change for the same original records even after sorting
      And each bulk check or uncheck is a single history step

  Rule: A selection script carries the complete selection draft

    # Automation: SelectionScriptTests.test_all_workbook_child_types_copy_the_complete_script_as_independent_selection
    Scenario: Copy hidden rows into paired Correlation and Trend tables
      Given both Ref and Raw are linked to the same Workbook records
      When the engineer chooses Copy WKB Selection with excluded rows hidden
      Then Ref and Raw show the same participating rows in source order
      And copying again with hiding disabled reveals all rows without changing participation

    Scenario: Transfer a selection to another ordering of the same sources
      Given source records have checked and unchecked participation
      And the selection has filter rows with AND and OR conditions
      And it has search, row visibility and Hide excluded rows settings
      When the engineer copies the Selection Script and applies it in another window
      Then conditions and view settings are retained
      And participation follows source identity rather than the displayed row number
      And identity uses only Wafer ID, Lot ID, PAD Name and Die
      And changed SME names and paths do not affect the transferred selection
      And source values remain unchanged

    Scenario: Keep the copied recipe current
      Given the Selection Script panel is open
      When the engineer changes a filter, participation or a view setting
      Then the script reflects that draft
      And cancelling Data selection leaves the owning window unchanged

    # Automation: SelectionScriptTests.test_swap_exchanges_entire_filter_pools_and_preserves_empty_filter
    # Automation: SelectionScriptTests.test_unfiltered_view_complements_filter_expression_and_round_trips
    Scenario: Swap filter values and inspect rows outside the filter
      Given a filter has Available Values and Filter Pool entries
      When the engineer swaps the pools
      Then every value moves to the opposite pool
      When the engineer chooses Unfiltered rows
      Then only rows outside the filter appear with the current search applied
      And the selection script preserves this view

    # Automation: SelectionScriptTests.test_selection_script_buttons_undo_and_redo_whole_clipboard_paste
    Scenario: Undo and redo editing a Selection Script
      Given Selection Script is visible to the left of the Data selection table
      When the engineer pastes a different recipe and clicks Undo
      Then the editor restores the previous script in one step
      When the engineer clicks Redo
      Then the pasted recipe returns for Apply Script

    # Automation: SelectionScriptTests.test_selection_script_can_restore_an_applied_version
    Scenario: Load a previously applied Selection Script
      Given a script changed participation and the filter view in the current Data selection dialog
      When the engineer clicks Undo in the Selection Script panel
      Then the previous recipe is shown and the current selection stays in effect
      When the engineer clicks Apply Script
      Then the previous participation and filter view are restored
      And Redo can load the later recipe for another Apply Script

    # Automation: SelectionScriptTests.test_selection_script_confirms_short_and_long_imports_without_resetting_unmatched_checks
    Scenario: Confirm partial Selection Script coverage before changing the draft
      When a pasted script has extra records or does not cover every current row
      Then the engineer can cancel without changing the table or the pasted script
      And continuing keeps unmatched checkbox states and applies the imported view settings

    Scenario: Refuse an incompatible script without losing the current selection
      Given a window already has a selection
      When an imported script has no matching records or lacks necessary filter values
      Or it has an unsupported version or invalid checkbox values
      Then an explanation is displayed
      And the current selection remains unchanged

  Rule: Workbook selection remains shared until the child accepts a local change

    Scenario: Inspect the parent selection and then change it locally
      Given a child follows Match Workbook selection
      When the engineer opens its Data selection
      Then the filters, checked states and Hide excluded rows match the Workbook
      When the engineer accepts a changed selection in the child
      Then the child switches to Full data and applies its own selection
      And the parent selection and complete source tables remain unchanged

  Rule: Spectra participation controls plotted files and export

    Scenario: Apply participation in Spectra Viewer
      Given multiple channels belong to one SME file
      When the engineer opens Data selection from the Data menu
      Then that SME appears once
      When the engineer changes participation and chooses Apply
      Then the corresponding spectrum tree checks and curves update
      And the selection view survives saving and reopening a Spectra file

    Scenario: Export only checked original SME files
      Given checked and unchecked spectra reside in source folders
      When the engineer chooses Export Checked Spectra
      Then only checked existing SME files are copied into their source folder hierarchy
      And their bytes are unchanged and can be loaded again
      And missing sources or existing destination files are reported before copying
      And no SME file is generated from reconstructed measurements

  Rule: Die Maps retain all sites and share only compatible layouts

    Scenario: Select and toggle unchecked sites without rebuilding the page
      Given checked sites are blue and unchecked sites are light gray
      When the engineer left-drags a rectangle inside one Die Map
      Then every enclosed site is selected including unchecked sites
      When the engineer double-clicks a site
      Then its spectrum check state toggles
      And the existing plots, labels, sizes and axes remain in place

    Scenario: Share participation with matching Die layouts
      Given the current wafer has a consistent checkbox state for each Die
      When the engineer chooses Apply to Similar Wafer
      Then only wafers with the same Die ID set receive that participation
      And every corresponding X and Y difference must be less than 0.4 mm
      And source coordinates and measurement values remain unchanged

  Rule: Finding available filter values supports several search terms

    # Automation: SelectionScriptTests.test_find_values_uses_exact_commas_and_substring_spaces
    Scenario: Find multiple values and apply their checkbox choices
      Given a column filter lists available values with existing checkbox choices
      When the engineer finds values using search terms separated by commas or spaces
      Then values matching any term are shown regardless of letter case
      And English and Chinese commas match complete values and ignore whitespace around each term
      And a query without commas matches any of its space-separated substrings
      And a trailing comma can make a single search term exact
      And empty terms are ignored
      And searching alone preserves every checkbox choice
      When the engineer checks the visible values and accepts the filter
      Then those chosen values filter the selection table
      And the same choices transfer through Selection Script

  # Executable scenarios: tests.test_selection_script,
  # tests.test_workbook_copy_data and tests.test_spectra_workbook.
