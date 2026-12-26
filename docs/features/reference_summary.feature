Feature: Summarize multi-vendor reference exports
  Metrology engineers need a consistent, checked batch output from vendor files
  without changing the original measurements or crowding the desktop with raw rows.

  Rule: A summary run publishes only complete checked output

    Scenario: Summarize a NOVA batch
      Given one or more NOVA CSV exports are selected
      When the engineer runs Reference Summarizer
      Then complete duplicate measurement rows are removed
      And the source CSV files are not modified
      And channels, files, issues, provenance and schemas are sheets in one Excel report
      And an HTML summary lists vendor metadata beside the measurement output
      And the measurement CSV name identifies the wafer, lot and PAD where available
      And the output folder name includes the original measurement date where available
      And the window shows counts, checks and generated files instead of a 100-row preview

    Scenario: Cancel a running batch
      Given a Reference Summarizer batch is running
      When the engineer cancels the batch
      Then no incomplete output folder is published

    Scenario: Read surplus trailing empty fields and consolidate LBH flags
      Given NOVA data records have extra trailing empty CSV fields
      When the engineer runs Reference Summarizer
      Then all declared measurement values and original source row identities are retained
      And extra nonempty fields and short records still produce errors
      And the original _LBH columns are replaced by one LBH column
      And LBH is 0 only when all original flags are NO_LBH, otherwise it is 1

    Scenario: Choose a vendor without introductory prose
      Given the Reference Summarizer window is open
      Then the source panel is titled Vendor
      And the page title and introductory and vendor-processing paragraphs are absent

  Rule: CDSEM1 workbooks remain independent measurement batches

    Scenario: Summarize a CDSEM1 workbook
      Given a CDSEM1 workbook contains CD and non-CD records on its first worksheet
      When the engineer runs Reference Summarizer
      Then only ACD_No=CD records from the first worksheet are summarized
      And the workbook produces CD Pivot, CD Results and Checks sheets
      And the source workbook is not combined with another CDSEM1 workbook

    Scenario: Read a confirmed single wafer without identity columns
      Given a single-wafer CDSEM1 file has no Wafer_ID or Lot_ID columns
      When the engineer runs Reference Summarizer
      Then both identity columns remain empty and chips are grouped by Chip_X and Chip_Y
      And MP names retain their spelling, case and first appearance order
      And CD Pivot retains its Common and per-MP field groups
      And CD Results, Results CSV and Checks describe the same measurements

    Scenario: Reject ambiguous measurements instead of overwriting them
      Given CDSEM1 records have the same chip and MP name
      When only their SourceRow values differ
      Then only the first complete measurement is retained
      When their measurement values differ
      Then that source file fails with a conflict report
      And blank MP names or Chip coordinates also fail with their source rows

  Rule: All vendors accept CSV and first-sheet Excel input

    Scenario: Read equivalent vendor records through either transport
      Given equivalent NOVA, PMISH, KLA or CDSEM1 records in CSV, XLSX and XLSM
      When the engineer selects files or scans source folders
      Then all three formats are available
      And parsing produces the same measurements and vendor field order
      And other Excel worksheets and temporary lock files are ignored
      And source files remain unchanged

    # Automation: ReferenceInputFormatTests.test_ref_summary_accepts_optional_channel_fields_and_changing_measurements
    # Automation: ReferenceInputFormatTests.test_kla_retains_blocks_with_any_missing_channel_fields
    # Automation: ReferenceInputFormatTests.test_kla_batch_keeps_channels_when_every_file_lacks_test_id
    # Automation: CDSEMCompatibilityTests.test_batch_readers_preserve_measurements_when_every_file_lacks_result
    Scenario: Keep measurements when optional channel values or parameters are absent
      Given reference files contain different measured parameters
      And any optional field can be absent from every file in the batch
      And every CDSEM1 file in a batch may omit Result and provide other measurements
      When the engineer summarizes the reference files
      Then all valid measurements are retained
      And columns shared by the output are blank where a source omitted the parameter
      And the merged NOVA, KLA, and PMISH measurement CSVs list fields supplied by at least one source

  Rule: Coordinate comparison uses explicit one-to-one wafer links

    # Automation: ReferenceAlignmentTests.test_independent_source_selections_remember_filtered_rows
    Scenario: Select Ref and Raw points independently
      When the engineer opens Ref Data Selection or Raw Data Selection
      Then filtered wafers on that side have unchecked locked points
      And clearing the wafer filter restores the manual point choices
      And analysis includes a pair only when both points are checked

    # Automation: ReferenceAlignmentTests.test_wafer_views_sort_and_filter_without_rewriting_sources
    # Automation: ReferenceAlignmentTests.test_wafer_filters_refresh_all_analysis_tabs_and_survive_reopen
    Scenario: Manage whole wafers on either side of Wafer Alignment
      When the engineer filters or sorts the Ref or Raw wafer list
      Then the corresponding table follows the visible wafers without changing source row identities
      And only pairs matching both wafer filters appear in XY Bias, Ref Data and Raw Data
      And Correlation, Trend, Ref WaferMap and Ref Radius Plot use the same pairs
      And reopening the workspace retains the filters
      And clearing the filters restores the pairs without relinking

    # Automation: ReferenceAlignmentTests.test_alignment_csv_restores_filters_and_unlinks_hidden_wafers
    # Automation: ReferenceAlignmentTests.test_filter_sort_link_and_csv_round_trip_preserve_source_rows
    # Automation: ReferenceAlignmentTests.test_csv_one_sided_wafers_and_invalid_flags
    # Automation: ReferenceAlignmentTests.test_filter_only_import_changes_only_known_rows_and_supports_an_empty_side
    Scenario: Exchange wafer links and independent Ref and Raw filters in one CSV
      When the engineer exports the current wafer alignment
      Then Ref Filter precedes Ref Wafer ID, Raw Filter precedes Raw Wafer ID and Link is last
      And each wafer appears once on its own side with its original identifiers
      And identical unlinked wafers share a row with Link 0
      And a missing side has blank identifiers and a blank filter
      And a filtered side has filter -1 and forces Link 0 without changing the open alignment
      And importing restores the filters and links only rows with Link 1
      And clearing the filters after import leaves the unlinked rows unlinked

    # Automation: ReferenceAlignmentTests.test_invalid_link_filter_rows_warn_without_changing_alignment
    Scenario: Reject a link to a filtered wafer
      When the CSV contains Link 1 with either filter set to -1
      Then the warning identifies the conflicting rows and nothing is applied

    # Automation: ReferenceAlignmentTests.test_alignment_xlsx_and_legacy_csv_validate_unpaired_and_unknown_wafers
    Scenario: Import older wafer alignments
      When the engineer imports a six-column CSV or the All wafers sheet of an older workbook
      Then rows with both identities are paired and current filters are preserved

    # Automation: ReferenceAlignmentTests.test_import_previous_nine_column_csv_and_report_malformed_row
    # Automation: ReferenceAlignmentTests.test_invalid_export_keeps_previous_csv
    Scenario: Preserve existing files and recognize the earlier CSV column order
      Then the previous nine columns are recognized by name
      And malformed CSV quoting identifies the affected row
      And duplicate or missing link endpoints cannot overwrite an existing export

    # Automation: ReferenceAlignmentTests.test_partial_csv_keeps_missing_partners_and_skips_dependent_rows
    # Automation: ReferenceAlignmentTests.test_partial_alignment_import_skips_whole_unknown_pairs_and_preserves_unrelated_links
    Scenario: Import an alignment covering a different set of wafers
      When a file contains a pair with an unknown partner
      Then the entire pair is skipped and unaffected links are preserved
      And rows that would break a link to an omitted partner are skipped together
      And the engineer reviews the Ref and Raw counts and proposed changes before applying them
      And cancelling or finding no matching rows leaves the alignment unchanged

    Scenario: Align Ref wafer blocks while Raw order is fixed
      Given Summary output has loaded into Ref and Raw Data has been pasted
      And wafers are identified by selected Wafer, Lot and PAD or Slot columns
      When the engineer drags a Ref wafer into an available Raw wafer position
      Then its complete table rows move together and that wafer pair is linked
      And Raw wafer order remains fixed unless the engineer unlocks it
      And a wafer cannot be used in two links

    Scenario: Compare sorted coordinates with different source units
      Given explicitly linked Ref and Raw wafers have chosen absolute coordinates and units
      When the engineer sorts each wafer by X then Y in the chosen directions
      Then both source tables reorder whole rows and retain their source row identities
      When the engineer plots coordinate Bias
      Then Ref is converted into the selected Raw coordinate unit
      And each linked wafer has one Trend with X and Y Bias equal to Raw minus Ref in that unit
      And trends follow the displayed Raw wafer order
      And unlinked wafers are not plotted
      And the window reports missing physical coordinates

    # Automation: ReferenceAlignmentTests.test_raw_order_pairs_ambiguous_fields_by_numeric_field_xy_before_restoring_raw
    # Automation: ReferenceAlignmentTests.test_linked_order_buttons_restore_original_anchor_and_preserve_pairs_after_sort
    Scenario: Reorder Ref to match the original Raw order
      Given the Ref and Raw wafers have explicit links
      And Apply sort has reordered both tables
      When the engineer clicks Raw order on Wafer Alignment
      Then Raw returns to its original row order
      And linked Ref rows follow the matching Raw rows
      And equal-length wafers without a complete unique Field X/Y match pair by ascending Field X then Field Y
      And exact coordinate ties retain their relative order
      And incomplete Field coordinates on either side preserve current positional pairs
      And source row identities and wafer links are preserved

    Scenario: Reorder Raw to match the original Ref order
      Given the Ref and Raw wafers have explicit links
      When the engineer clicks Ref Order on Wafer Alignment
      Then Ref returns to its original row order and linked Raw rows follow
      And source row identities and wafer links are preserved
      When the engineer clicks Recover order at the end of the four sorting buttons
      Then Ref and Raw each return to their own original row order independently

    Scenario: Compare common points in wafer links of different lengths
      Given at least one linked wafer has more Ref points than Raw points
      When the engineer plots coordinate Bias
      Then only points with uniquely matching Field X and Field Y are compared in that link
      And other valid linked wafers still have their own Trends
      And the original worksheet rows are retained

    Scenario: Paste Raw Data with unavailable physical coordinates
      Given Raw Data contains NA coordinates but valid FIELD X and FIELD Y indices
      When the engineer pastes into the Raw table using Ctrl+V
      Then original NA strings and wafer identities are retained
      And Field sorting works without inventing physical coordinates
      And plotting Bias reports the missing coordinates and source rows

    Scenario: Plot labelled coordinate text and sequence numbers
      Given the input uses Seq for Die Seq and supplies X/Y coordinates with axis prefixes
      When the engineer draws XY Bias, Trend, WaferMap or Radius
      Then the plot reads Seq as the die identifier and extracts the signed coordinate values
      And the original coordinate strings, die labels and source row identities are preserved
      And each XY Bias panel title identifies only the linked Raw wafer
      And selecting one XY Bias point immediately marks every linked panel and analysis plot

    Scenario: Scroll linked-wafer trends
      Given linked wafer trends are drawn in three columns by default
      When the engineer uses the ordinary mouse wheel over a curve
      Then the page scrolls and the plot range is unchanged
      When the engineer holds Ctrl and uses the mouse wheel
      Then only the pointed plot zooms
      And changing the column count retains existing curves and zoom
      And a sparse grid keeps each plot the same size with space to the right and below
      And no Add Compare action is offered

  Rule: Folder selection can span multiple source directories

    Scenario: Select overlapping source folders
      Given two source folders and their shared parent are selected
      When the engineer accepts the folder selection
      Then supported vendor files are scanned recursively
      And each source path is included only once
      And only checked source files are summarized

  Rule: Ref output selection keeps independent working data

    Scenario: Edit Ref and Raw tables with Match Workbook navigation
      Given the engineer opens Wafer Alignment with Ref and Raw measurements
      When the engineer presses Ctrl+Shift+Arrow in either measurement table
      Then the selection extends to the next populated data boundary
      When the engineer double-clicks a row number
      Then the same row is selected and revealed in the other table
      When the engineer holds Ctrl and scrolls either table
      Then both measurement tables keep aligned scroll progress

    Scenario: Summarize metadata when loading an existing Ref CSV
      Given an existing Ref output CSV includes instrument and wafer metadata
      When the engineer loads its folder from the Summary tab
      Then an HTML summary is written beside the CSV with instrument and recipe information first
      And choosing a Ref output in the Summary tab shows that output's HTML and selects it in the analysis tabs
      And opening an HTML summary shows it inside the Summary tab
      And the selected output's folder path and files are visible in the Summary tab
      And the selected CSV and any preexisting notes are preserved

    Scenario: Switch between earlier Ref outputs
      Given two earlier summary CSVs are loaded as Ref outputs
      And each output has its own edited Raw Data and plotted wafer links
      When the engineer chooses an output from either Wafer Alignment or XY Bias
      Then both Ref output selectors show the chosen absolute path
      And that output's Raw Data, links and trends are restored
      And the analysis tabs use that output's successful alignment

    Scenario: Switch to a Ref output before plotting XY Bias
      Given the current Ref output has been plotted and another has not
      When the engineer chooses the unplotted output
      Then the analysis tabs remain available with empty data tabs
      When Plot XY Bias succeeds for the new output
      Then Data immediately shows the new matched rows in original Raw order

    # Automation: ReferenceAlignmentTests.test_data_menu_applies_match_workbook_selection_to_analysis_and_xy_bias
    Scenario: Plot only reference measurements in WaferMap and Radius
      Given the current Ref output has been plotted in XY Bias
      When the engineer draws a plot on Ref WaferMap or Ref Radius Plot
      Then the plot uses the aligned Ref measurements
      When the engineer applies Data selection from the Data menu
      Then the analysis tabs and XY Bias use the same included rows for this output
      And Hide excluded rows hides each unchecked pair in both Wafer Alignment tables
      And Copy Reference omits hidden pairs and wafers excluded by either filter
      And visible unchecked rows retain blank positions for pasting in Raw order

    # Automation: ReferenceAlignmentTests.test_analysis_data_waits_for_plot_and_copies_reference_in_raw_input_order
    Scenario: Copy every column shown in aligned Ref Data
      Given a Ref sheet is paired with a Raw sheet in Wafer Alignment
      When the engineer opens Copy Reference
      Then the available columns match Ref Data, including aligned Wafer ID and Die Seq
      And the copied rows retain their Raw input order with blanks at unpaired positions when wafer filters are clear

    # Automation: ReferenceAlignmentTests.test_invalid_saved_group_options_leave_current_reference_document_intact
    Scenario: Reject invalid saved Group settings without changing the open Reference workspace
      Given the engineer already has a Reference workspace open
      When another workspace cannot be opened because its Group settings are invalid
      Then the open workspace retains its data and save location

    # Automation: ReferenceAlignmentTests.test_analysis_data_waits_for_plot_and_copies_reference_in_raw_input_order
    Scenario: Use Raw coordinates for paired Reference plots
      Given Ref and Raw have been aligned and each has its own original Die identifiers
      Then Raw Data displays the original Raw columns in their original column order
      And Ref Data includes the aligned Wafer, Die and coordinate columns
      When the engineer chooses a different Die column on the Raw side
      Then both Trend sources use that Raw Die column for their paired rows
      And the Ref WaferMap and Radius use the aligned Raw X and Y coordinates

    Scenario: Reopen a saved Reference workspace
      Given the Ref outputs have distinct Raw tables, links, mappings and plot states
      When the engineer saves a .ref file and reopens it without the original Ref CSVs
      Then the saved Ref and Raw worksheet values and original row identities are recovered
      And each output retains its own plotted or unplotted state
      And saving the workspace does not generate a new HTML summary

    Scenario: Choose Y axes for Trend comparisons
      Given the engineer has overlaid two parameters in Trend
      When the engineer chooses automatic, always one, or always two Y axes in the Analysis menu
      Then the Trend redraws using that choice
      And saving and reopening the Reference workspace restores the choice and automatic median ratio threshold

    # Automation: ReferenceSummaryTests.test_ref_save_suggests_wafer_and_date_and_writes_only_the_workspace
    Scenario: Suggest a Reference workspace name in the file picker
      Given the engineer is saving a new Reference workspace
      When the engineer chooses Save
      Then the file picker opens directly with the vendor, wafer identity and current local minute in the suggested filename
      And only the Reference workspace is written

    Scenario: Use Match Workbook Groups in Reference analysis
      Given linked Ref and Raw measurements are plotting in the analysis tabs
      When the engineer opens Group settings from the Groups menu
      Then the same Head, Mark, Group and Plot labels controls used by Match Workbook are available
      And every Group settings column can be filtered, including TestFlag, Head, Mark and Group
      And Set Test Flag is available and right-click flag changes update the same settings
      When the engineer enables Groups and applies them
      Then Trend, Wafer Mean / Sigma and plot labels use the selected classification
      When the engineer opens Manage groups and selects Show Wafer
      Then wafer identity captions and group boundaries follow that selection
      And saving and reopening the Reference workspace restores the grouping choices

    # Automation: ReferenceAlignmentTests.test_replacement_reference_rows_use_their_own_test_flags
    Scenario: Group replacement Raw measurements by their own TestFlag
      Given a Reference analysis already has applied Groups
      When the engineer replaces the Raw measurements with values containing different TestFlags
      Then the affected measurements are grouped using the replacement TestFlags

  Rule: XY Bias can inspect and edit its aligned measurement points

    Scenario: Edit points by mouse without breaking the Bias curves
      Given XY Bias has been drawn for linked Ref and Raw wafers
      When the engineer drags a box with Ctrl and Shift held
      Then those points are added without zooming
      When the engineer clicks blank plot space
      Then the point selection clears
      When the engineer double-clicks a point
      Then it is removed from the plot
      When the engineer Shift-double-clicks a point
      Then its paired row is unchecked and the curves join the remaining points

    Scenario: Review both die layouts from XY Bias
      Given XY Bias has been drawn for linked Ref and Raw wafers
      When the engineer opens Die Map
      Then Ref coordinates are orange and Raw coordinates are blue
      And the two sources can be displayed together or independently using the legend
