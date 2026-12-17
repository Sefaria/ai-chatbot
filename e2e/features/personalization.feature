# Approved by Penina Levy in the review sheet, 2026-12-02.
# Interface text is written as its Weblate key in quotes ("area.element.role"), not the wording.
# The step looks the key up in the interface language, so a wording change in Weblate doesn't
# break the story. Quoted text that is not a key (what the learner types, URLs) stays as text.
# ai-chatbot has no BDD pipeline yet: Playwright does not run this file. It documents the
# approved behavior until a pipeline like Sefaria-Project's (e2e-tests/feature-specs) exists here.
@personalization
Feature: Personalized answers in the Library Assistant
  A signed-in learner is told when an answer was personalized, and can get to their
  personalization settings from the chat.

  Background:
    Given I am logged in
    And I have a profile

  # CHAT-TOAST-1
  Scenario: The first personalized answer shows the toast
    When I ask "What is a mitzvah?" and the answer is personalized
    Then I see "assistant.personalization.toast.text"
    And I see a link "assistant.personalization.toast.manage.link"
    And I see a button "assistant.personalization.toast.dismiss.aria"

  # CHAT-TOAST-2
  Scenario: An answer that isn't personalized shows no toast
    When I ask "What is a mitzvah?" and the answer is not personalized
    Then I don't see "assistant.personalization.toast.text"

  # CHAT-TOAST-3
  Scenario: Logged-out visitors never see the toast
    Given I am a logged-out visitor
    When I ask "What is a mitzvah?"
    Then I don't see "assistant.personalization.toast.text"

  # CHAT-TOAST-4
  Scenario: Dismissing the toast hides it for good
    Given I see "assistant.personalization.toast.text"
    When I click the "assistant.personalization.toast.dismiss.aria" button
    And I start a new chat and get a personalized answer
    Then I don't see "assistant.personalization.toast.text"

  # CHAT-TOAST-5
  Scenario: A toast left alone comes back in the next chat
    Given I see "assistant.personalization.toast.text"
    When I start a new chat and get a personalized answer
    Then I see "assistant.personalization.toast.text"

  # CHAT-TOAST-6
  Scenario: Manage opens personalization settings
    Given I see "assistant.personalization.toast.text"
    When I click the "assistant.personalization.toast.manage.link" link
    Then the Library Assistant settings open at "assistant_settings.profile.title" (Sefaria-Project key)
    And the toast doesn't come back

  # CHAT-TOAST-7
  Scenario: The toast doesn't cover the end of the answer
    Given I am scrolled to the end of the conversation
    When the toast appears
    Then the last line of the answer is visible above the toast

  # CHAT-TOAST-8
  Scenario: Screen readers hear the toast and its buttons
    When the toast appears
    Then a screen reader announces "assistant.personalization.toast.text"
    And the Manage link's spoken label is "assistant.personalization.toast.manage.aria"
    And the close button's spoken label is "assistant.personalization.toast.dismiss.aria"

  # CHAT-TOAST-9
  @mobile
  Scenario: Dismissing on a phone doesn't open the keyboard
    Given I see "assistant.personalization.toast.text"
    When I tap "assistant.personalization.toast.dismiss.aria"
    Then the keyboard is not open

  # CHAT-MENU-1
  Scenario: The menu leads to personalization settings
    When I open the assistant's menu
    And I click the "assistant.menu.personalization" link
    Then the Library Assistant settings open at "assistant_settings.profile.title" (Sefaria-Project key)

  # CHAT-HE-1
  Scenario: The toast and menu are in Hebrew
    Given the interface language is Hebrew
    When I ask "מהי מצווה?" and the answer is personalized
    Then I see "assistant.personalization.toast.text"
    And I see a link "assistant.personalization.toast.manage.link"
