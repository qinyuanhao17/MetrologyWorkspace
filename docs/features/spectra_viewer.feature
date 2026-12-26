Feature: Review spectral measurements by wafer
  Metrology engineers need to load SME spectra from nested folders, compare
  channels, and connect spectra to physical wafer positions without losing
  source identity or blocking the workspace.

  Rule: Tree and Die Map share spectrum actions

    # SpectraViewerTreeTests.test_channel_summary_counts_instrument_angle_pairs_without_duplicate_footer
    Scenario: Monitor checked spectra
      When the engineer checks or unchecks spectra
      Then the tree footer shows the checked count alongside total spectra and channels
      And the hidden count includes unchecked spectra only when Hide Excluded is enabled
      And highlighting spectra leaves the checked count unchanged

    # SpectraMapWindowTests.test_die_map_labels_switch_in_place_and_follow_pages
    Scenario: Change point labels across Die Map windows
      Given a Spectra, Bias, analysis or alignment Die Map is open with Die labels
      When the engineer switches Labels to Field XY or Absolute XY (mm)
      Then the visible cards and subsequent pages show the chosen coordinates
      And coordinate labels are smaller than Die labels and absolute coordinates show one decimal place
      And hovering in any mode shows Field XY and the detailed absolute coordinates
      And missing field components display a question mark
      And the measurement positions, selection and participation stay unchanged

    # Executable acceptance checks: tests.test_spectra_group_interactions.
    Scenario: Use the same selected-spectrum actions in either view
      Given a spectrum is selected in the tree or Die Map
      When the engineer opens either context menu
      Then checking, TestFlag, Mark, Highlight, BSL, tree and export actions are available in both
      And Check Unselected in a map applies within the clicked Wafer, Lot and PAD
      And similar-wafer actions use the clicked map or the single selected measurement set

    # Automation: DieMapSelectionTests.test_ctrl_box_adds_dies_and_wheel_keeps_the_full_wafer_in_view
    Scenario: Box-select dies while keeping the full wafer visible
      Given a Die Map is open
      When the engineer drags a selection box while holding Ctrl
      Then the boxed dies are added to the selection
      And the wafer stays at its original scale during selection and wheel scrolling

    Scenario: Enter only configured TestFlags on map points
      Given map points are selected and the configured TestFlags include 0, 1 and -1
      When the engineer types -1 while the map has focus
      Then the selected spectra receive TestFlag -1 and Undo can restore the previous flags
      And entering an unconfigured number leaves assignments and configured values unchanged
      And typing in other controls does not assign flags

  Rule: Spectrum color categories retain measured curves

    # Executable acceptance checks: tests.test_spectra_group_interactions.
    Scenario: Compare spectra by source Folder or TestFlag
      Given checked spectra span folders, wafers and configured TestFlags
      When the engineer chooses Color by Folder or Color by TestFlag
      Then spectra in the same category and channel share a color and labeled legend entry
      And full folder paths distinguish folders with the same short name
      And each immediate subfolder of the selected folder has one color across channels and deeper folders
      And Filter By Folder lists each subfolder separately and skips shared wrapper folders by default
      And the path list includes every single-child level up to the first branch or last folder
      And unchecking a subfolder excludes only its spectra, including those in deeper folders
      And changing the selected folder regroups the tree and the main and floating plots
      And unassigned spectra belong to TestFlag 0
      And measured samples, checks and selection are retained
      And TestFlag edits and Undo update main and floating plots
      And saving and reopening retains the chosen color mode
      And 3-sigma analysis retains its existing Wafer and channel grouping

    Scenario: Compare spectra by applied Group
      Given checked spectra belong to different Head and Mark groups
      When the engineer chooses Group under Color By
      Then spectra in each applied Group and channel share a color and legend entry
      And spectra without an assignment appear under Unassigned
      And applying Group changes and using Undo update the main and floating plots
      And saving and reopening retains Group coloring

    Scenario: Compare hierarchical Marks by Group level
      Given checked spectra have the Marks DOE/POR and DOE/POR-
      When the engineer chooses Level 1 under Group coloring
      Then the two Mark paths share the DOE color
      When the engineer chooses Level 2
      Then the two Mark paths have distinct colors
      And saving and reopening retains the level

  Rule: Local classification reuses Workbook Group and Mark definitions

    Scenario: Copy current Workbook Groups independently of source paths
      Given loaded spectra and a Workbook have the same Wafer, Lot, PAD and Die identities
      When the engineer copies WKB Groups
      Then the accepted Head and Mark classifications are copied by those four fields
      And later Workbook changes do not replace the Viewer's local classification
      And conflicting duplicate identities prevent the copy and unmatched spectra remain unassigned
      And spectrum checks are retained and copied Test Flags also update Spectra Info

    Scenario: Assign a Mark to a selected spectrum branch
      Given a branch of spectra is selected in the tree
      When the engineer chooses Set Mark in the tree context menu
      Then the Wafer caption shows Wafer ID followed by a vertical separator and its Mark
      And each legend prefixes its caption with the Mark and a vertical separator
      And multiple Marks on one wafer are shown together
      And the Die Map card and point tooltips show the matching Group names
      And existing curves, colors and axes remain unchanged
      And Undo and Redo restore classification without changing participation

    Scenario: Configure local groups and resize legends
      Given the Viewer is independent or has copied Workbook classification
      When the engineer applies local Head and Mark settings
      Then the classification captions update without altering spectral measurements
      And Enable Groups can hide and restore those captions
      When the engineer drags a legend divider
      Then the legend column width and section heights can be adjusted and a double-click restores default proportions
      And classification and divider proportions survive Spectra document or Workbook child saving

    Scenario: Append a durable composite Mark instead of replacing it
      Given a selected spectrum has the Mark Old
      When the engineer adds POR with Append
      Then Old/POR is one named Mark available for Group classification
      And replacing that assignment with POR leaves only POR
      And a new local Mark list starts with POR as fallback followed by POR+ and POR-
      And existing Workbook and saved custom Mark definitions remain available

    Scenario: Hide excluded spectra in Group settings
      Given Hide excluded rows in tables is enabled in Spectra Viewer
      When the engineer applies Data Selection
      Then Group settings shows only checked spectra in Raw Data order
      And Set Test Flag and Load TestFlag leave hidden spectra unchanged
      And rechecking a spectrum restores its row with its previous TestFlag

    Scenario: Discard unconfirmed Spectra Viewer Group flags
      When the engineer accepts edits in Set Test Flag inside Group settings
      Then only the Group settings draft changes
      And Cancel, Escape or closing Group settings discards the draft
      And only Apply in Group settings saves the flags and updates Spectra Info

    Scenario: Review identifiable rows with shared Test Flags
      Given Group settings and Spectra Info refer to the same loaded spectra
      Then the Group table identifies each row by Wafer, Lot, PAD and Die
      When the engineer edits a Group TestFlag and applies
      Then Spectra Info and Die Map use that same flag
      When the engineer edits a flag in Spectra Info or Die Map
      Then the applied Group flags stay unchanged until the engineer applies the report flags to Group
      And shared Undo and Redo restore the flag values

  Rule: Explicit highlights and plot keyboard actions preserve source data

    Scenario: Highlight a spectrum independently of transient selection
      Given a spectrum is selected in the tree
      When the engineer enables Highlight in the context menu
      Then its visible channels use a thick bright magenta foreground stroke
      And clicking blank space clears selection without clearing Highlight
      And hidden or unchecked spectra remain hidden
      And existing curve objects, samples and axes are retained
      And the highlight survives Spectra document or Workbook child saving

    Scenario: Uncheck selected spectra from a focused plot
      Given selected spectra are plotted in the main or enlarged plot window
      When the engineer presses U while that plot has focus
      Then those selected spectra are unchecked
      And typing U in a text editor does not uncheck spectra

  # Executable interaction acceptance: tests.test_spectra_group_interactions.

  Rule: The spectrum tree preserves declared wafer identity

    Scenario: Sort within the hierarchy and restore the original ordering
      Given spectra are grouped and some are checked and selected with manual plot axes
      When the engineer clicks a spectrum tree column heading
      Then its siblings sort by that column with numeric Die and Field ordering
      And clicking that heading again reverses the order
      When the engineer double-clicks any tree column heading
      Then default source ordering returns without changing checks, selection or plot axes

    Scenario: Load the supplied SME batch
      Given the engineer has the supplied nested SME folders
      When the engineer loads the folders
      Then every readable spectrum appears under its Wafer, Lot and Pad
      And spectra within a Pad are ordered by Die Seq
      And unreadable files are reported without hiding readable spectra

    Scenario: Open a PAD before its spectrum rows are created
      Given the Wafer and Lot branches are open
      And a PAD contains spectra whose rows have not yet been displayed
      When the engineer clicks the PAD expansion arrow
      Then the PAD opens and shows its spectra in Die order
      When the engineer closes and reopens the PAD
      Then the same spectrum rows appear without duplicates

  Rule: Internal SME names preserve business metadata

    Scenario: Reclassify spectra without changing their participation
      Given spectra are checked and selected with a plot zoom in place
      When the engineer chooses Wafer ID, Lot, PAD Name or Die under Filter By
      Then the chosen field becomes the first tree grouping
      And remaining source identities are retained in lower groups
      And checked and selected spectra and plot ranges stay unchanged

    Scenario: Count available angular channels once
      Given several spectra share an instrument and AOI/AZI combination
      When their summary is displayed
      Then that combination counts as one channel across all files and Dies
      And channels without angle metadata use the instrument and Channel ID
      And completed loading statistics are shown only below the tree

    Scenario: Review all source metadata without leaving the tree
      Given the engineer has loaded spectra
      When the engineer expands a Pad
      Then each spectrum row shows its Wafer, SME name, Lot, Tool SN and PAD
      And the row also shows Die Seq, FIELD X/Y, time, folder and channel identity
      And there is no separate file-count column

    Scenario: New naming identifies Tool SN and PAD separately
      Given an SME named "AIT0200.00-01_AIT0200.15_A03-090_CELL-45_Die1_C-1_R5"
      When the engineer loads it
      Then its Wafer is "AIT0200.00-01"
      And its Tool SN is "A03-090"
      And its PAD is "CELL-45"
      And its FIELD coordinates are "-1" and "5"

    Scenario: Legacy naming uses the date as PAD
      Given an SME named "AIT0080.00-22_AIT0080.42_A03-090_2026-8-21-10-53-55_Die1_C-3_R4"
      When the engineer loads it
      Then its Tool SN is "A03-090"
      And its PAD is "2026-8-21-10-53-55"

    Scenario: Keep spectrum rows concise
      Given the engineer has loaded spectra with measurement times
      When the engineer expands a Pad
      Then each spectrum is labelled by its Die number
      And its original measurement time remains available in the Time column

  Rule: Only selected spectra are plotted

    Scenario: Select one measurement from a Pad
      Given a Pad contains multiple spectrum files
      When the engineer checks one spectrum
      Then only that spectrum contributes curves to the display
      And the other files remain available in the tree

  Rule: Plotted channels can be compared or suppressed

    Scenario: Distinguish wafers sharing the same channels
      Given different wafers contain the same instrument channels
      When the engineer checks those spectra
      Then each wafer and channel combination has a distinct curve colour
      And matching legends include the wafer name
      And colours stay stable when checking again or changing classification
      And hiding one legend entry affects only that wafer and channel
      And the physical channel count does not multiply by the number of wafers

    Scenario: Choose plot blocks from the Options menu
      Given the engineer has checked one or more spectra
      When the engineer clears N under Options and Views
      Then the N block is removed from the layout
      And the remaining blocks expand into the available space
      And the view choices stay open for further changes
      And the legend section is hidden when all of its plots are disabled

    # Automation: SpectraGroupInteractionTests.test_double_click_legend_swatch_updates_curves_and_saved_palette
    # Automation: SpectraGroupInteractionTests.test_spectrum_palette_has_sixteen_presets_and_eight_reusable_custom_slots
    Scenario: Recolor a spectrum from its legend
      When the engineer double-clicks a color block and chooses a color
      Then the legend and the main and floating plots use the new color
      And the picker offers two rows of eight preset colors and a row of eight custom slots
      And check marks identify colors of visible curves and their tooltips name the corresponding legend entries
      And custom colors stay available when the picker reopens in the same viewer
      And cancelling a color change keeps the previous color
      And reopening the workspace restores the chosen color

    # Automation: SpectraViewerTreeTests.test_vertical_legends_and_paired_psi_delta_plots
    Scenario: Review Psi and Delta independently
      Given the engineer has enabled all spectrum views
      Then the plot column shows N, C, S, Psi, Delta and Reflectance from top to bottom
      And Psi and Delta share a resizable section and retain separate axes
      When I double-click either plot
      Then one enlarged window shows Psi above Delta

    Scenario: Hide a channel
      Given several checked spectra contain the same instrument channel
      When the engineer double-clicks its channel legend text
      Then all curves for that channel are hidden
      When the engineer double-clicks the legend again
      Then the curves are restored

  Rule: Large selections remain manageable

    Scenario: Delete only selected spectrum branches from the session
      Given one or more spectrum rows or folded classification branches are selected
      When the engineer chooses Delete Tree
      Then only those spectra are removed from the session and linked plots and maps
      And source files on disk remain unchanged
      And Delete Tree is disabled when no spectra are selected

    Scenario: Check and collapse the spectrum collection
      Given several Wafer branches are available
      When the engineer chooses Check All Spectra from the tree menu
      Then every spectrum becomes selected for drawing
      When the engineer folds the tree
      Then every Wafer branch is collapsed
      When the engineer unfolds the tree
      Then the Wafer, Lot and Pad branches are visible again

  Rule: An individual plot can be inspected closely

    Scenario: Edit axes from the native plot menu
      Given spectra are plotted in the main window or a floating copy
      When the engineer right-clicks the plotting area
      Then the native View All, X axis, Y axis and Mouse Mode menu is available
      And manual axis ranges update that plot
      When the engineer chooses View All
      Then the full measured wavelength range is restored without extra X padding

    Scenario: Add spectra with a second selection box
      Given spectra are selected in a plot
      When the engineer drags a box with Ctrl and Shift held
      Then spectra inside the box are added without zooming

    Scenario: Use spectra commands from the plot menu
      Given spectra are drawn in the viewer
      When the engineer right-clicks the plot
      Then spectrum commands are available alongside plot navigation commands
      And Fold Tree, Unfold Tree and Delete Tree appear only on the tree menu

    # Automation: SpectraGroupTests.test_head_only_captions_and_select_group_split_one_wafer
    Scenario: Select applied Groups from a legend
      Given two spectra on one wafer have different Heads
      Then the wafer and legend captions include both Group names
      When I turn off one Group under Select Group
      Then only that Group is hidden in the selected plot family and its enlarged plots
      And the spectrum checks stay unchanged

    # Automation: SpectraViewerTreeTests.test_hide_crossed_out_only_hides_existing_struck_legend_items
    Scenario: Hide crossed-out legend entries once
      When I choose Hide Crossed Out in a legend
      Then only entries already crossed out in that legend disappear
      And newly crossed-out entries remain visible until I repeat the command
      And Show All restores the entries and curves

    Scenario: Select wafers from a legend
      Given spectra from different wafers are drawn
      When the engineer turns a wafer off with Select Wafer in a legend
      Then only that wafer's curves in the legend section are hidden
      When the engineer chooses Hide All
      Then every wafer visibility checkbox in that section is off
      And spectrum checks and selection are retained

    Scenario: Fit all spectrum plots with one button
      Given the engineer has zoomed into main and floating spectrum plots
      When the engineer clicks View All in the viewer header
      Then every spectrum plot fits its measured wavelengths and both value axes where present
      And the checked and selected spectra are retained

    # Automation: SpectraViewerTreeTests.test_wavelength_limits_crop_mueller_only_and_survive_view_all
    Scenario: Review Mueller spectra over a selected wavelength interval
      Given measurements at 200, 300 and 400 nm are drawn
      When the engineer sets the Mueller wavelength interval to 275.5 through 350 nm
      Then the main and floating Mueller plots include only the 300 nm sample
      And fitting the plots keeps the Mueller interval while NCS fits all measured wavelengths
      And clearing both bounds restores all measured wavelengths to the Mueller plots

    Scenario: Zoom and enlarge a plot
      Given the engineer has drawn at least one plot
      When the engineer drags a rectangle inside it
      Then the chart zooms to that rectangle
      And the Auto Range button remains available in the corner
      When the engineer double-clicks the plot
      Then an enlarged floating copy opens

    Scenario: Align measurement plot axes
      Given N, C, S, Psi, Delta and Reflectance plots are visible
      When the engineer compares their frames
      Then every plot has a complete four-sided axis frame
      And their X axes have the same visible length
      And their horizontal-axis title remains Wavelength (nm)
      And they do not repeat a Y-axis title

    Scenario: Compare channels on white plots with tight wavelength limits
      Given several instrument channels are plotted
      When the engineer compares the plots
      Then plot backgrounds are white
      And channel colours follow the Tableau Category10 palette
      And channel colours agree between the legend and every plot
      And AOI and AZI labels use whole degrees without changing channel identity
      And wavelength limits span the visible data without extra padding

    Scenario: Connect a curve to its wafer position
      Given checked spectra are visible in plots and wafer maps
      When the engineer selects a spectrum curve
      Then that spectrum is highlighted in the plots, tree and wafer map
      When the engineer clicks a blank part of a plot
      Then those highlights are cleared without changing the checked spectra

    Scenario: Clear linked selection from chart whitespace
      Given spectra are selected in the tree, main plots, floating plots and wafer maps
      When the engineer clicks blank space in a wafer map or a chart window
      Then every linked selection and highlight is cleared
      And the same applies to the blank space around the chart panels
      And checked spectra and current plot ranges stay unchanged
      And clicks on measurement points and Ctrl multi-selection still work

    Scenario: Review several spectra together
      Given several spectra are available in the tree and wafer maps
      When the engineer selects spectra with Ctrl and clicks a selected spectrum again
      Then that spectrum leaves the selection while the others remain highlighted
      And the selection agrees between the tree, plots and wafer maps
      When the engineer extends a tree selection with Shift
      Then the intervening spectrum rows are also selected

    Scenario: Change participation for selected spectra
      Given several spectra or Wafer, Lot and PAD branches are selected
      When the engineer chooses Uncheck Selected from a tree or wafer-map menu
      Then only the selected spectra stop contributing curves and wafer points
      And the selection remains available for Check Selected
      When the engineer chooses Check Selected
      Then those spectra contribute again without changing other spectra

    # Automation: SpectraViewerTreeTests.test_duplicate_and_empty_legends_collapse_and_drag_back_without_hiding_plots
    # Automation: SpectraViewerTreeTests.test_distinct_legends_stay_open_and_empty_mueller_collapses
    Scenario: Keep only distinct channel legends expanded by default
      Given the Mueller legend and the other channel legends have identical entries or the other legends are empty
      When the engineer views the plots
      Then only the Mueller legend is expanded and all enabled plots remain visible
      And dragging a divider restores the corresponding legend
      And legends with different entries from Mueller remain expanded by default

    Scenario: Browse channel legends by plot family
      Given several instruments supply different spectral measurements
      When the engineer compares the channel legends
      Then the legend column between the tree and plots lists Mueller, NCS, Psi Delta and Reflectance from top to bottom
      And each section lists only channels that supply its measurements
      And overflowing channel lists can be browsed with the mouse wheel

    Scenario: Identify the selected spectrum clearly
      Given several spectra are drawn together
      When the engineer selects a spectrum
      Then its curves become thicker than the other curves
      And its Psi and Delta curves both use solid lines

    Scenario: Find a selected spectrum in the channel legends
      Given checked spectra have legends grouped by Wafer or SME Name
      When the engineer selects spectra in the tree or on a curve
      Then their corresponding legend entries are highlighted with bold labels and thicker color samples
      And more than one matching legend entry can remain highlighted
      And offscreen matching entries are brought into view
      And checks, hidden channels, colors and plot ranges remain unchanged
      When the engineer clears the spectrum selection
      Then the legend highlights are also cleared

    Scenario: Select spectra from a legend entry
      Given the plot legend groups checked spectra by Folder or Group
      When the engineer clicks a legend entry
      Then its checked spectra are selected in the tree, main plots and floating plots
      And the spectrum checks and curve visibility stay unchanged

    Scenario: Resize the plot layout
      Given several spectral plots are visible
      When the engineer drags a plot boundary
      Then a boundary preview follows the pointer
      And plot sizes update when the boundary is released
      And neighbouring panes can narrow or collapse so another plot occupies their space
      When the engineer double-clicks any splitter handle
      Then its panes return to their default proportions
      And the tree occupies approximately one eighth of the initial width
      And the six spectrum rows occupy approximately one fifth of the initial width

    Scenario: Color spectra by wafer identity or individual SME file
      Given several checked spectra have Wafer, Lot, PAD and channel identities
      When Color By is Wafer
      Then each Wafer ID, Lot and PAD combination has distinct colors for its channels
      When Color By is SME Name
      Then each source file has distinct colors for its channels
      And legends and floating plots use the same colors
      And checks, selection, source values and manual plot ranges remain unchanged
      When spectra are unchecked and checked again
      Then unchanged colors and legend entries are retained

    Scenario: Keep aggregate GRR curves meaningful when coloring individual files
      Given Color By is SME Name
      When the engineer switches to 3-Sigma
      Then statistics remain per wafer and channel
      And Color By shows Wafer without splitting the statistical sample into individual files
      When the engineer returns to Original or Residual
      Then the previous SME Name color choice is restored

    Scenario: Zoom without changing the measured curve
      Given several spectra with missing measurements are plotted together
      When the engineer zooms into a wavelength interval
      Then the visible curves match the full-data rendering
      And missing measurements still create gaps
      And thick selected curves remain complete at the view edges
      When the engineer restores the full wavelength range
      Then every original sample is available again

  Rule: Checked spectra can be compared with a BSL or summarized for GRR

    Scenario: Restore hidden channels from a legend section
      Given some channels have been hidden by double-clicking a legend
      When the engineer right-clicks one legend section and chooses Show All
      Then that section's channels are restored without changing spectrum participation
      And channels in unrelated legend sections remain hidden
      And no Show All buttons occupy the legend headers

    # Automation: SpectraGroupInteractionTests.test_baseline_and_plot_mode_shortcuts_from_main_and_floating_plot
    Scenario: Control the baseline and plot modes from the keyboard
      Given the engineer has selected one spectrum
      When the engineer presses B
      Then the spectrum becomes the baseline and Residual is active
      And Alt+O, Alt+R, Alt+S and Alt+A select Original, Residual, 3-Sigma and Wafer Average respectively
      And C clears the baseline
      And typing in a text field does not change the baseline

    # Automation: SpectraGroupInteractionTests.test_residual_skips_only_the_baseline_even_when_another_source_matches_exactly
    Scenario: Calculate residuals from a single baseline spectrum
      Given exactly one spectrum is selected in the tree
      When the engineer chooses Set as BSL
      Then its identity is shown and its tree row is marked
      And plots switch to Residual without checking the BSL
      And its matching BSL channel is subtracted from each checked spectrum at exactly equal wavelengths
      And the residual is measured minus BSL
      And the baseline itself is omitted without changing its check state
      And a different spectrum with zero residual remains visible
      And missing values and unmatched wavelengths remain gaps without interpolation
      And ambiguous or unmatched channels are reported
      When the engineer deletes the BSL from the session
      Then Residual is disabled and plots return to Original

    Scenario: Cancel a baseline without removing source spectra
      Given a baseline is set and Residual is active
      When the engineer chooses Clear BSL in the spectrum tree menu
      Then the baseline identity and bold row marker are cleared
      And plots return to Original and Residual is disabled
      And spectrum participation, selection and source records remain unchanged

    Scenario: Display GRR three-sigma curves independently for each wafer and channel
      Given several spectra are checked for one or more wafers and channels
      When the engineer chooses Options Plot Mode 3-Sigma
      Then each wafer and channel has one curve of three times the sample standard deviation
      And the sample divisor is n minus one at each exact wavelength
      And wavelengths with fewer than two finite observations remain gaps
      And no baseline is required and no mean plus or minus band is drawn
      And clicking a summary curve selects all its contributing spectra
      And legend visibility does not change the statistical sample

    Scenario: Inspect and leave a calculation mode
      Given residual or three-sigma results are displayed
      When the engineer opens a floating copy or chooses Original
      Then main and floating plot titles and data agree with the chosen mode
      And original measurement arrays and source files remain unchanged

  Rule: Wafer maps reflect checked spectra

    Scenario: Control displayed wafer maps from Wafers
      Given Die Map has spectra from several wafers
      When the engineer chooses Hide All from Wafers
      Then all wafer map tiles are hidden and their visibility checkboxes are off
      When the engineer checks one wafer
      Then only that wafer map is displayed and the spectrum checks are retained

    Scenario: Inspect checked spectra on a wafer
      Given checked spectra have valid millimetre coordinates
      When the engineer opens the wafer map
      Then each Wafer, Lot and PAD combination appears on one point map
      And the map title contains its Wafer, Lot and PAD
      And the map shows the wafer outline, measurement points and Die numbers
      And no interpolated surface is drawn
      And each spectrum file contributes at most one point
      When the engineer selects a point
      Then its spectrum and tree entry are highlighted

    Scenario: Select wafer points by dragging a rectangle
      Given checked spectra appear as measurement points on wafer maps
      When the engineer drags a rectangle with the left mouse button
      Then points inside the rectangle are selected without changing the wafer view range
      And every spectrum at a selected coincident point is selected
      And the spectrum tree and curve highlights follow that selection
      When the engineer holds Ctrl or Shift while dragging another rectangle
      Then those points are added to the selection
      When the engineer draws an empty rectangle without a modifier
      Then the selection is cleared

  Rule: Loading keeps the workspace responsive

    Scenario: Work while folders are being read
      Given the engineer starts loading a large nested folder
      When the engineer continues using the workspace
      Then progress remains visible
      And the load can be cancelled without replacing existing data

    Scenario: Read a folder containing encrypted files
      Given a folder contains readable SME files and TSD encrypted files
      When the engineer loads the folder
      Then the readable spectra remain available
      And encrypted files are reported separately with their source paths
      And the report asks for decrypted SME copies from an authorized environment
      When the engineer adds the same folder again
      Then each unchanged encrypted file is still reported only once

    Scenario: Keep existing plots stable while loading and selecting
      Given the engineer has zoomed into checked spectra
      When a long loading filename is displayed
      Then the plot sizes remain unchanged
      When the engineer adds the same unchanged spectra or highlights a curve
      Then the existing plot ranges remain unchanged

    Scenario: View all preserves the current selection and colors
      Given differently colored wafers are drawn and one spectrum is highlighted
      When the engineer clicks the A button to view all wavelengths
      Then the axes return to the complete wavelength range
      And the tree selection, curve highlight and assigned colors remain unchanged
      And this applies to main, Mueller, dual-axis and floating plots

    Scenario: Update checked spectra without rebuilding unrelated wafer curves
      Given checked spectra from multiple wafers are drawn with manually chosen axes
      When the engineer unchecks or rechecks one spectrum
      Then only its wafer and channel groups need updated curve data
      And unrelated curves and their screen caches remain available
      And the manual axes remain unchanged in main and floating plots
      And rechecking restores the original curve overlap order

    Scenario: Hide and restore a legend group without rebuilding curves
      Given checked wafer and channel groups are drawn
      When the engineer hides or restores one legend group
      Then the existing curves and screen caches are reused
      And hidden curves cannot appear in screen images or exports
      And manually chosen axes remain unchanged
      And enabled automatic axes follow the visible data

    Scenario: Draw a dense collection in steps
      Given a large collection of spectra is checked
      When the charts need to be drawn
      Then drawing progress advances between charts
      And the engineer can uncheck the collection before drawing finishes
      And repeated repaints preserve the measured curves

    Scenario: Resize a dense plot collection without blocking input
      Given the engineer has drawn a dense collection of spectra
      When the engineer changes fullscreen or drags a plot boundary
      Then controls remain responsive while the charts update
      And the final curves preserve the complete native curve shapes at the new size

    Scenario: Inspect smooth dense curves without changing measured samples
      Given many colored spectra contain narrow peaks and missing observations
      When the engineer views the complete wavelength range
      Then curve edges are antialiased
      And dense screen geometry may be simplified with a quarter physical pixel tolerance
      And missing observations still appear as gaps
      And source samples and native export geometry remain unchanged
      When the engineer zooms into a peak
      Then screen geometry is regenerated for the new scale with complete local detail

    Scenario: Keep only the latest dense selection
      Given a dense collection is still being drawn
      When the engineer unchecks selected spectra before drawing finishes
      Then the plots and floating copies eventually show only the remaining checked spectra
      And obsolete background images cannot replace those results
      When the engineer closes the viewer
      Then its queued drawing work is cancelled

  Rule: Spectra can belong to a Match Workbook

    Scenario: Use the same Viewer appearance from either entry point
      Given a Spectra Viewer is opened from the main window and another from a Match Workbook
      Then their controls and layout use the same application theme
      When the engineer switches between the light and dark themes
      Then both Viewers update their appearance
      And the Workbook child's save shortcuts still target its owning Workbook

    Scenario: Keep complete wafers at a fixed readable size
      Given a map page contains twelve wafers with long identity titles
      When the engineer resizes the map window or opens the last page
      Then every wafer outline and measurement point remains inside its plot
      And maps occupy fixed columns and keep the same size during loading and resizing
      And scrollbars expose maps outside the available window area
      And long titles wrap above the plots without clipping the measurement area

    Scenario: Change participation for points outside a selected region
      Given some points are selected within one wafer
      When the engineer chooses Check Unselected or Uncheck Unselected on that wafer
      Then only its unselected points change participation
      And selected points and other wafers keep their participation

    Scenario: Export checked original spectra and recover unavailable files
      Given checked spectra refer to original SME files in source folders
      When the engineer exports checked spectra
      Then a child window shows progress while the original bytes are copied with their folders
      And the common source root folder is omitted while its internal folders are retained
      And long folder paths work for batch exports and subsequent reading
      When an original file cannot be copied
      Then the engineer can restore it and Retry or Skip that file
      And the completed report lists every file that remains unavailable and its error
      And existing target files are never overwritten and no SME is generated
      When the engineer cancels or closes the export window
      Then waiting work stops and files created by that export are rolled back

    Scenario: Read Mueller elements with one-based matrix labels
      Given measured Mueller spectra are displayed in a four by four grid
      Then the first row is labelled M11, M12, M13 and M14
      And the last row is labelled M41, M42, M43 and M44
      And enlarged plot windows use the same labels
      And each element retains its measured data and saved axis settings

    Scenario: Hide and restore legend groups from the context menu
      Given plotted spectra have checked and selected states and manual axes
      When the engineer chooses Hide All in a legend's context menu
      Then that legend's curve groups are hidden
      And checked states, selected spectra and manual axes remain unchanged
      When the engineer chooses Show All in the same menu
      Then those groups become visible again
      And hidden groups absent from that legend remain hidden

    Scenario: Carry source spectra and choices with the Workbook
      Given a named Spectra Viewer child contains checked spectra and a baseline
      When the engineer saves and reopens the Match Workbook
      Then the child restores source measurements and metadata without reading the original SME paths
      And check states, colors, baseline, analysis mode and manual axes are restored
      And opening an unchanged child does not mark the Workbook modified
      When the engineer unchecks a restored spectrum
      Then the Workbook has unsaved changes

    Scenario: Remove only one Spectra window
      Given two named Spectra children belong to a Match Workbook
      When the engineer confirms deletion of one child
      Then the other child and other analysis tools retain their data and choices
      And original SME files are unchanged

  Rule: Spectra can be saved independently

    Scenario: Save a Workbook child as a portable Spectra file
      Given a Workbook Spectra child has checked spectra and a baseline
      When the engineer chooses Save Spectra As
      Then a .spec file contains the source samples and current settings
      And the parent Workbook is not saved or marked clean
      When the engineer opens the .spec file independently
      Then the spectra and analysis choices are restored without the original SME files

    Scenario: Saving shortcuts prioritize the owning Workbook
      Given a Spectra child belongs to a Match Workbook
      When the engineer presses Ctrl+S or Ctrl+Shift+S
      Then the owning Workbook's Save or Save As action runs
      And the separate Spectra save actions have no conflicting shortcuts
      Given a Spectra Viewer is opened independently
      Then Ctrl+S and Ctrl+Shift+S save or save as a .spec file

    Scenario: Preserve the current session when opening an invalid file
      Given spectra are loaded in the viewer
      When the engineer opens a .spec with unsupported settings
      Then an error is reported before replacing the current spectra

  Rule: Channel grouping controls legends and baseline matching

    # SpectraViewerTreeTests.test_residual_follows_channel_slider_without_reselecting_baseline
    # SpectraAnalysisTests.test_grouped_baseline_averages_distinct_channels_at_each_exact_wavelength
    Scenario: Change matching fields while viewing residuals
      Given a baseline file with several channels at the same AOI and AZI
      When the engineer groups by angles alone
      Then each measured curve subtracts the mean of valid baseline values at each exact wavelength for those angles
      And adding CH restricts the baseline to the same channel number across instruments
      And adding Instrument also requires the same instrument without selecting a new baseline

    # SpectraViewerTreeTests.test_custom_channel_fields_merge_models_and_channel_ids_independently
    # SpectraViewerTreeTests.test_channel_only_legend_keeps_wafers_separate_for_average
    Scenario: Restore custom channel fields from older files
      When the engineer reopens a file with CH disabled and instrument models merged
      Then UVSE 3 and UVSE 4 with the same AOI and AZI share one channel
      And ignoring the Color By value merges legend entries while preserving per-wafer averages
      And reopening the file restores the selected fields

    # SpectraViewerTreeTests.test_channel_slider_groups_display_but_preserves_physical_averages
    Scenario: Adjust the channel grouping beside the wavelength range
      When the engineer moves the slider beside the Channel Level label from left to right
      Then the left position groups channels by the AOI and AZI pair
      And the middle position also separates channel numbers within each angle pair
      And the right position also separates instruments identified in the source data
      And wafer averages and three-sigma calculations still use separate physical channels
      And the saved workspace restores the grouping level

  Rule: Spectra Info follows the current source values

    # SpectraInfoWorkflowTests.test_sync_only_applied_viewer_group_flags_with_undo_redo
    Scenario: Manage flag values in Set Test Flag
      When the engineer opens Set Test Flag
      Then all flag values including zero can be edited by double-clicking
      And changing zero updates eligible unassigned rows while keeping zero available for resets
      And the engineer can add, rename or delete values
      And individual rows are edited in Group settings

    # SpectraGroupTests.test_wkb_group_copy_is_one_time_local_and_persists_with_draggable_legend
    Scenario: Copy applied Group flags from the workbook
      When the engineer copies WKB Groups
      Then matched spectra have applied Group flags including zero
      And Undo restores those values after a local edit

    # Automation: SpectraInfoWorkflowTests.test_sync_only_applied_viewer_group_flags_with_undo_redo
    # Automation: SpectraGroupInteractionTests.test_chart_flags_apply_to_viewer_group_and_undo_together
    Scenario: Apply Test Flag edits to the current viewer's Groups
      When the engineer sets a flag from the tree, Data menu, report, plot or Die Map
      Then the report and the viewer's applied Group flags change together, including resets to zero
      And one Undo or Redo updates both without changing the parent Workbook or unrelated Group drafts

    # Automation: SpectraInfoWorkflowTests.test_legacy_unapplied_flags_can_still_be_reconciled
    Scenario: Reconcile existing differences in an older report
      Given saved report flags differ from the viewer's applied Group flags
      Then a yellow warning counts visible Test Flags that differ from applied Group flags
      When the engineer clicks Copy TestFlag from Group in Spectra Info
      Then matching spectra use the last locally applied flags, including zero
      When the engineer instead clicks Apply TestFlag to Group
      Then the displayed spectra update the applied flags and the warning clears
      And the pending draft and parent workbook are unchanged
      And Undo and Redo reverse and repeat either transfer

    # Automation: SpectraInfoWorkflowTests.test_load_spectra_info_matches_shuffled_csv_and_preserves_flags_when_absent
    Scenario: Load a reordered Spectra Info CSV without changing the workbook
      Given checked spectra have unique matches in Raw Data
      When the engineer loads an exported Spectra Info CSV in a different order
      Then the report displays the imported measurement strings in original Raw Data order
      And Raw Data and Reference stay unchanged
      And a Test Flag column updates only matching spectra while an absent column preserves existing flags
      And one undo restores the prior measurement columns and flags
      And duplicate or ambiguous matches, invalid matched flags or zero matches prevent the import
      When the CSV contains extra rows or omits checked spectra
      Then the engineer sees coverage and the number of extra rows before importing
      And cancelling leaves the report and undo history unchanged
      And continuing imports only matched rows and preserves the rest

    # Automation: SpectraInfoWorkflowTests.test_open_info_tracks_reloaded_metadata_and_exports_current_values
    Scenario: Preserve the full measurement time when copying to Excel
      Given Spectra Info contains a 17-digit measurement time
      When the engineer uses Ctrl+C, Copy Table or Copy Column
      Then each copied Time field has the same leading tab and all 17 digits as the CSV export
      And the report still displays the original timestamp

    # Automation: SpectraInfoWorkflowTests.test_workbook_report_uses_checked_reference_mappings_and_updates_live
    Scenario: Report the checked Workbook parameters alongside SME metadata
      Given the Workbook has one or more checked reference mappings
      When the engineer opens Spectra Info
      Then optional measurement columns default to those checked mappings
      And Wafer ID and the other standard report fields appear once using SME metadata
      And Choose Columns lists available Reference columns even when their Match mappings are unchecked
      When the engineer checks an additional Reference column and applies the choice
      Then that column is included in both report variants and survives reopening the Workbook
      When the engineer changes the checked mappings
      Then the open report follows the new defaults and keeps explicit choices from the picker

    # Automation: SpectraInfoEditTests.test_picker_all_and_none_keep_required_columns_and_share_report_choices
    Scenario: Choose optional columns for Spectra Info and XY
      Given the engineer opens Choose Spectra Info columns
      Then the picker shows Spectra Info and XY
      When the engineer chooses All or None on a picker tab
      Then the optional columns on that tab are checked or unchecked as a group
      And the nine standard Spectra Info columns stay checked wherever they appear
      When the engineer applies the choices
      Then the With Test Flag report matches Spectra Info and also shows editable Test Flag

    # Automation: SpectraInfoEditTests.test_delete_column_shifts_report_and_exports_without_changing_source
    Scenario: Remove and restore a report column without changing measurements
      Given a Spectra Info tab has visible optional columns
      When the engineer deletes an optional column using the header or table context menu
      Then the remaining columns shift left without an empty placeholder
      And optional reference columns are shared by Spectra Info and With Test Flag
      And copying and export omit the deleted column
      And Workbook and SME source columns remain unchanged
      And Undo restores the column and Redo removes it again
      And the report projection survives Spectra document or Workbook child save and reopen
      When the engineer reopens the picker with the Choose Columns button
      Then the deleted column is unchecked and can be checked again before applying

    # SpectraInfoEditTests.test_flag_spreadsheet_shortcuts_follow_report_rows_and_group_warning
    # SpectraInfoEditTests.test_invalid_flag_paste_is_atomic_and_other_columns_are_read_only
    Scenario: Edit the Test Flag column as a spreadsheet
      Given the With Test Flag report is in Raw Data order
      When the engineer pastes an integer column starting at one Test Flag cell
      Then the pasted cells stay selected and one Undo reverses the whole edit
      And the applied Group flags follow the paste without a mismatch warning
      And copying, cutting, clearing and redoing edits preserve the other columns
      And invalid pastes leave all flags unchanged

    Scenario: Edit reversible Test Flags in the report
      Given Spectra Info and Die Map are open for the same spectra
      When the engineer edits a report Test Flag to an integer
      Then the exact report row's spectrum flag updates in Die Map and the report
      And 1 is green, -1 is red and 0 has no flag
      And malformed noninteger input leaves the flag unchanged
      And plots, axes and spectrum check states are retained
      When the engineer uses Ctrl+Z or Ctrl+Shift+Z in the report or Die Map
      Then the shared flag and report-column edits are undone or redone

    Scenario: Review measured coordinates with Workbook participation
      Given checked spectra have measured XY coordinates and matching Workbook Raw Data
      When the engineer opens the Spectra Info XY tab
      Then Wafer ID, Lot ID, PAD Name, Die Seq, FIELD X, FIELD Y, X(mm) and Y(mm) are shown
      And measured coordinates come from SME rather than the Workbook or a derived Field grid
      And missing coordinates stay empty and numeric precision is retained
      And rows follow the original Raw Data order including after participation changes
      And copying and CSV export contain only current participating spectra

    Scenario: Review coordinates without Workbook Raw Data
      Given spectra are loaded independently or the Workbook Raw Data is empty
      When the engineer opens Spectra Info
      Then an XY tab is available without a Workbook connection
      And rows use natural Wafer ID, Lot ID, PAD Name and numeric Die Seq order
      And repeated Dies are ordered by measurement time with a stable source-path tie break
      And no Reference row pairing is fabricated

    Scenario: Filter participation using measured coordinates
      Given Data selection includes the spectra X(mm) and Y(mm) columns
      When the engineer filters by a coordinate and changes the matching checkboxes then applies
      Then the XY table and exports follow the updated spectrum participation
      And the Selection Script and saved Spectra document retain the coordinate filter

    Scenario: Keep an open report current while editing its Workbook
      Given Spectra Info is open for checked spectra in a Match Workbook
      When the engineer edits a Reference value or column name
      Then both report tabs update without reopening or manually refreshing
      And copying or exporting uses the updated values in original Raw Data order
      When the engineer changes Raw Data so a checked spectrum no longer matches
      Then the report shows the matching issue and blocks copying and export
      When the engineer undoes that edit
      Then valid report rows and copying and export become available again

    Scenario: Follow the active Workbook Raw Data and reloaded spectra
      Given Spectra Info is open for checked spectra in a Match Workbook
      When the engineer switches between Preview and Final Raw Data
      Then the report follows the active original Raw Data order
      And the Spectra Viewer's check states remain unchanged
      When an updated spectrum is reloaded and its Raw Data pairing is valid
      Then both report tabs and copied and exported values use its current metadata

  Rule: Die Map PAD outlines use a separate Field grid

    Scenario: Review a single map in a compact window
      Given a Die Map is open from a Workbook or Spectra Viewer
      Then its window can shrink to one map tile width
      And the wafer keeps equal XY scale and equal padding on all four sides
      And regular-weight titles and close Die labels remain readable
      And extra fixed-size maps remain available through scrollbars

    Scenario: Draw common PAD dimensions without moving measurement points
      Given a wafer has absolute XY coordinates and Field X/Y indices
      When its Die Map is opened
      Then three reference points determine one common width and height rounded to 0.01 mm
      And Field (0,0) has its PAD lower-left corner at the plot origin
      And other PADs start at their Field indices multiplied by the common dimensions
      And measurement points retain their absolute XY coordinates
      And light gray grid lines fill the entire wafer including unmeasured cells
      And each grid line ends at the wafer circle without drawing outside it
      And shared borders are drawn once beneath the points
      When checks or selections change
      Then existing PAD borders are retained

  # Executable PAD acceptance checks: tests.test_spectra_pad_geometry and tests.test_spectra_map.
  # Executable report acceptance checks: tests.test_spectra_info.
  # Executable Workbook acceptance checks: tests.test_spectra_workbook.
  # Executable acceptance checks: tests.test_sme_spectra,
  # tests.test_spectra_viewer and tests.test_spectra_map.
  # Reproducible resize probe: scripts/benchmark_spectra_splitter.py.
