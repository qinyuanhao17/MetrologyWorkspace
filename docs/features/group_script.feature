Feature: Copy Group settings between analytical workspaces
  Engineers reuse Head, Mark and combined Group definitions without changing
  source measurements or data participation.

  # Executable acceptance checks: tests.test_group_script.
  Scenario: Paste a Group recipe into a differently ordered table
    Given source and target have the same Wafer, Lot, PAD and Die identities in different row orders
    When the engineer copies the Group Script and pastes it into the target Group settings
    Then TestFlags and Marks follow those identities rather than row positions
    And Head names, combined Groups and Group display options are retained
    And source measurement strings and target data participation are unchanged
    And the recipe remains a draft until Apply in Group settings

  Scenario: Reject an ambiguous or incomplete recipe
    Given the target already has accepted Groups
    When a pasted script has conflicting assignments for the same identity or lacks a target identity
    Then an explanation is shown and the existing draft and accepted Groups are unchanged

  Scenario: Apply copied Groups in Spectra Viewer
    Given spectra already have local Mark assignments
    When the engineer pastes a Group Script into the local Group settings and applies
    Then copied definitions and assignments replace the local classification
    And shared TestFlags update while spectral participation is retained
    And Undo restores the previous classification and flags

  # Automation: GroupScriptTests.test_group_script_undo_and_redo_preserve_text_and_wait_for_apply
  Scenario: Undo and redo editing a Group Script
    Given the engineer has opened Group Script
    When the engineer pastes a different recipe and clicks Undo
    Then the editor restores the previous script in one step
    When the engineer clicks Redo and applies the script
    Then the pasted classification is available in the Group draft

  # Automation: GroupScriptTests.test_group_script_can_restore_an_applied_version
  Scenario: Load a previously applied Group Script
    Given an applied script changed the Group draft
    When the engineer reopens Group Script and clicks Undo
    Then the previous recipe is shown without changing the Group draft
    When the engineer clicks Apply Script
    Then the previous definitions and TestFlags are restored to the draft
    And Redo can load the later recipe for another Apply Script
