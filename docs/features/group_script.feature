Feature: Copy Group settings between analytical workspaces
  Engineers reuse Head, Mark and combined Group definitions without changing
  source measurements or data participation.

  # Automation: MatchingWindowTests.test_chart_flags_apply_immediately_and_survive_group_cancel
  # Automation: WorkbookCopyDataTests.test_child_test_flag_detaches_groups_without_mutating_parent
  # Automation: SpectraGroupInteractionTests.test_chart_flags_apply_to_viewer_group_and_undo_together
  Scenario: Apply a chart TestFlag while editing Group settings
    Given other rows have unconfirmed edits in Group settings
    When the engineer sets TestFlag on selected points from a chart
    Then the selected flags take effect immediately in the chart's own window
    And Cancel discards the unconfirmed edits and keeps the chart changes

  # Executable acceptance checks: tests.test_group_script.
  Scenario: Paste a Group recipe into a differently ordered table
    Given source and target have the same Wafer, Lot, PAD and Die identities in different row orders
    When the engineer copies the Group Script and pastes it into the target Group settings
    Then TestFlags and Marks follow those identities rather than row positions
    And Head names, combined Groups and Group display options are retained
    And source measurement strings and target data participation are unchanged
    And the recipe remains a draft until Apply in Group settings

  # Automation: GroupScriptTests.test_partial_group_script_confirms_both_sides_and_keeps_unmatched_flags_and_marks
  Scenario: Confirm a Group Script that covers only some current rows
    When the Group Script has unmatched assignments or does not cover the whole table
    Then the engineer sees separate counts for uncovered rows and extra script records
    And cancelling keeps the pasted text and the existing draft
    And continuing imports the definitions and preserves unmatched TestFlag and Mark assignments

  Scenario: Reject an ambiguous or unrelated recipe
    Given the target already has accepted Groups
    When a pasted script has conflicting assignments for the same identity or no matching identities
    Then an explanation is shown and the existing draft and accepted Groups are unchanged

  Scenario: Apply copied Groups in Spectra Viewer
    Given spectra already have local Mark assignments
    When the engineer pastes a Group Script into the local Group settings and applies
    Then copied definitions and assignments replace the local classification
    And shared TestFlags update while spectral participation is retained
    And Undo restores the previous classification and flags

  # Automation: GroupScriptTests.test_group_script_undo_and_redo_preserve_text_and_wait_for_apply
  Scenario: Undo and redo editing a Group Script
    Given Group Script is visible to the left of the Group settings table
    When the engineer pastes a different recipe and clicks Undo
    Then the editor restores the previous script in one step
    When the engineer clicks Redo and applies the script
    Then the pasted classification is available in the Group draft

  # Automation: GroupScriptTests.test_group_script_can_restore_an_applied_version
  Scenario: Load a previously applied Group Script
    Given an applied script changed the Group draft
    When the engineer clicks Undo in the Group Script panel
    Then the previous recipe is shown without changing the Group draft
    When the engineer clicks Apply Script
    Then the previous definitions and TestFlags are restored to the draft
    And Redo can load the later recipe for another Apply Script
