/**
 * Page object for the <lc-chatbot> widget in the behaviour tests.
 *
 * Test code only: it is not a page, the widget never imports it, and the
 * build doesn't include it. It holds how tests find and use things in the
 * widget, so the tests themselves read as behaviour. Raw selectors live here
 * and nowhere else. Copy is looked up by i18n key in en.json, so a copy change
 * doesn't break the tests.
 *
 * The widget renders into an open shadow root, which Playwright locators
 * pierce on their own. Tooltip bubbles are portalled to document.body.
 */
import { readFileSync } from 'node:fs';
import { expect } from '@playwright/test';

const en = JSON.parse(
  readFileSync(new URL('../../src/i18n/locales/en.json', import.meta.url), 'utf-8')
);

const ANSWER_TIMEOUT_MS = 10_000;
// The token the demo page gets after "logging in". The mock chat server
// accepts any token.
const LOGGED_IN_USER_ID = 'test-user-token';
const LOGIN_PROMPT = '[data-testid="la-login-prompt"]';

/** English copy for an i18n key. */
export function t(key) {
  if (!(key in en)) {
    throw new Error(`Missing i18n key in en.json: ${key}`);
  }
  return en[key];
}

export class AssistantPage {
  /** @param {import('@playwright/test').Page} page */
  constructor(page) {
    this.page = page;
    this.host = page.locator('lc-chatbot');
  }

  /**
   * Open the demo page (index.html, served by `npm run dev`) as a logged-out
   * visitor: with no ?user-id it mounts the widget without one, the way the
   * host site shows it to a logged-out visitor.
   */
  async goto({ hostFreeAnswers } = {}) {
    // hostFreeAnswers: the free-answer limit the host page passes (anon-free-answers).
    const query = hostFreeAnswers === undefined ? '' : `?anon-free-answers=${hostFreeAnswers}`;
    await this.page.goto(`/${query}`);
    await expect(this.host).toHaveCount(1);
  }

  /**
   * Log in (or sign up). On the real site this ends with the page reloading
   * and the widget mounted for the user; the widget can't tell login from
   * sign-up, so one method covers both. Here: reopen the demo page with
   * ?user-id=<token>.
   */
  async logIn({ savedHideLauncher, token = LOGGED_IN_USER_ID } = {}) {
    // savedHideLauncher: the "Hide Ask button" choice saved to the user's account,
    // which the host passes as the hide-launcher attribute.
    const saved = savedHideLauncher === undefined ? '' : `&hide-launcher=${savedHideLauncher}`;
    await this.page.goto(`/?user-id=${encodeURIComponent(token)}${saved}`);
    await expect(this.host).toHaveCount(1);
  }

  /** Log out: on the real site the page reloads without a user-id. */
  async logOut() {
    await this.goto();
  }

  // Panel

  get panel() {
    return this.host.getByRole('dialog', { name: t('assistant.header.chatWindow') });
  }

  /** The closed assistant's "✦ Ask" pill (its name may add "your answer is ready"). */
  get trigger() {
    return this.host.getByRole('button', { name: t('assistant.floating_button.aria') });
  }

  async open() {
    if (await this.panel.isVisible()) return;
    await this.trigger.click();
    await expect(this.panel).toBeVisible();
  }

  async close() {
    await this.host.getByRole('button', { name: t('assistant.header.close.tooltip'), exact: true }).click();
    await expect(this.panel).toBeHidden();
  }

  /** Move the open floating panel to the sidebar. */
  async dock() {
    await this.host.getByRole('button', { name: t('assistant.header.dock.tooltip'), exact: true }).click();
    await expect(this.host.getByRole('button', { name: t('assistant.header.undock.tooltip'), exact: true })).toBeVisible();
  }

  /** Act as a Hebrew host page: interface-lang="he". */
  async useHebrew() {
    await this.host.evaluate((host) => host.setAttribute('interface-lang', 'he'));
  }

  // The host's own entry point (e.g. Sefaria's header pill)

  /** Act as the host page's entry point: send chatbot:open, as Sefaria's header pill does. */
  async actAsHostOpeningTheAssistant(detail = { source: 'header' }) {
    await this.page.evaluate((d) => document.dispatchEvent(new CustomEvent('chatbot:open', { detail: d })), detail);
  }

  /**
   * Act as the host's entry point while recording where the panel goes for the next
   * second, relative to where it started (px, how far it went each way). The panel
   * must be open. Found by role alone, so it works in any interface language.
   */
  async panelMovementWhenHostOpensTheAssistant(detail = { source: 'header' }) {
    const panel = this.host.getByRole('dialog');
    await panel.evaluate((el) =>
      Promise.all(el.getAnimations({ subtree: true }).map((animation) => animation.finished))
    );
    return panel.evaluate((el, d) => new Promise((resolve) => {
      const start = el.getBoundingClientRect();
      const moves = [];
      const began = performance.now();
      document.dispatchEvent(new CustomEvent('chatbot:open', { detail: d }));
      (function sample() {
        const now = el.getBoundingClientRect();
        moves.push({ x: now.left - start.left, y: now.top - start.top });
        if (performance.now() - began < 1000) requestAnimationFrame(sample);
        else resolve({
          up: Math.max(0, ...moves.map((m) => -m.y)),
          down: Math.max(0, ...moves.map((m) => m.y)),
          left: Math.max(0, ...moves.map((m) => -m.x)),
          right: Math.max(0, ...moves.map((m) => m.x)),
          end: moves[moves.length - 1],
        });
      })();
    }), detail);
  }

  /** Open the assistant the way the host's own entry points do (Sefaria's header and menu). */
  async openFromHost() {
    await this.page.evaluate(() =>
      document.dispatchEvent(new CustomEvent('chatbot:open', { detail: { source: 'header' } }))
    );
    await expect(this.panel).toBeVisible();
  }

  // Personalization toast and the text box it rests on

  /** The toast above the text box (inside its always-present live region). */
  get toast() {
    return this.host.getByTestId('personalization-toast');
  }

  /** The toast's live region: present, empty, whether or not the toast shows. */
  get toastLiveRegion() {
    return this.host.getByTestId('personalization-live-region');
  }

  get inputFooter() {
    return this.host.locator('footer.lc-chatbot-input');
  }

  get textBox() {
    return this.inputFooter.locator('textarea');
  }

  // Ask button setting (kebab menu → Ask button)

  get floatingButtonModal() {
    return this.host.getByRole('dialog', { name: t('assistant.floating_button_modal.title') });
  }

  get floatingButtonSwitch() {
    // Its accessible name is an analytics label that changes with its state, so find it by role.
    return this.floatingButtonModal.getByRole('switch');
  }

  get floatingButtonSignUpLink() {
    return this.floatingButtonModal.getByRole('link', { name: t('assistant.floating_button_modal.sign_up'), exact: true });
  }

  get floatingButtonLogInLink() {
    return this.floatingButtonModal.getByRole('link', { name: t('assistant.floating_button_modal.log_in'), exact: true });
  }

  get floatingButtonAccountSettingsLink() {
    return this.floatingButtonModal.getByRole('link', { name: t('assistant.floating_button_modal.account_settings'), exact: true });
  }

  /** The kebab menu item, by its visible text: "Hide Ask button" while it shows, "Show Ask button" while hidden. */
  floatingButtonMenuItem(action) {
    return this.host.getByRole('menuitem').filter({ hasText: t(`assistant.menu.${action}_floating_button`) });
  }

  async openMenu() {
    await this.host.getByRole('button', { name: t('assistant.header.moreOptions') }).click();
  }

  async openFloatingButtonSetting(action = 'hide') {
    await this.openMenu();
    await this.floatingButtonMenuItem(action).click();
    await expect(this.floatingButtonModal).toBeVisible();
  }

  /** Record the "Ask button hidden" choices the assistant tells the host (to save to the account). */
  async listenForLauncherVisibility() {
    await this.page.evaluate(() => {
      window.launcherVisibility = [];
      document.addEventListener('chatbot:launcher_visibility', (e) => window.launcherVisibility.push(e.detail.hidden));
    });
  }

  /** Record the names of the clicks the assistant sends to analytics. */
  async listenForClicks() {
    await this.page.evaluate(() => {
      window.trackedClicks = [];
      window.gtag = (command, event, params) => {
        if (event === 'assistant_click') window.trackedClicks.push(params.feature_name);
      };
    });
  }

  async trackedClicks() {
    return this.page.evaluate(() => window.trackedClicks);
  }

  async launcherVisibilityEvents() {
    return this.page.evaluate(() => window.launcherVisibility);
  }

  async closeFloatingButtonSetting() {
    await this.floatingButtonModal.getByRole('button', { name: t('assistant.floating_button_modal.done') }).click();
    await expect(this.floatingButtonModal).toBeHidden();
  }

  // The phone sheet's history entry (see src/lib/sheetHistory.js)

  /** Whether the browser is on the open sheet's history entry, as a host can tell. */
  async isSheetEntryCurrent() {
    return this.page.evaluate(() => history.state?.lcSheet === true);
  }

  /**
   * Act as the host navigating from a control inside the open sheet (Sefaria's Email
   * sign-up option): push its own page and remove the assistant. Like Sefaria, the
   * host puts the assistant back when Back returns to its page. Records the Back
   * navigations the host hears from then on.
   */
  async actAsHostOpeningAPageFromTheSheet(path) {
    await this.page.evaluate((url) => {
      const assistant = document.querySelector('lc-chatbot');
      const attributes = [...assistant.attributes].map(({ name, value }) => [name, value]);
      window.hostBacks = [];
      window.addEventListener('popstate', () => {
        window.hostBacks.push(location.href);
        if (location.pathname !== url && !document.querySelector('lc-chatbot')) {
          const again = document.createElement('lc-chatbot');
          attributes.forEach(([name, value]) => again.setAttribute(name, value));
          document.body.append(again);
        }
      });
      history.pushState({ hostPage: url }, '', url);
      assistant.remove();
    }, path);
    await expect(this.host).toHaveCount(0);
    // The custom element tears down its component a microtask after it's removed.
    await this.page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 0)));
  }

  async pressBack() {
    await this.page.evaluate(() => history.back());
  }

  /** The pages the host was told the browser went back to (actAsHostOpeningAPageFromTheSheet). */
  async hostBackNavigations() {
    return this.page.evaluate(() => window.hostBacks || []);
  }

  // Messages

  get messageList() {
    return this.host.getByRole('log', { name: t('assistant.messages.aria') });
  }

  get userMessages() {
    return this.messageList.locator('.message.user');
  }

  /** Answers only: not the welcome bubble, the loading bubble or limit notices. */
  get answers() {
    return this.messageList.locator(
      '.message.assistant:not(.limit-message):not(.empty-state *):has(.message-content)'
    );
  }

  get lastAnswer() {
    return this.answers.last();
  }

  async scrollMessagesToEnd() {
    await this.messageList.evaluate((el) => {
      el.scrollTop = el.scrollHeight;
    });
  }

  async isScrolledToEnd() {
    return this.messageList.evaluate((el) => el.scrollTop + el.clientHeight >= el.scrollHeight - 2);
  }

  // Input

  get input() {
    return this.host.getByRole('textbox', { name: t('assistant.input.aria') });
  }

  get sendButton() {
    return this.host.getByRole('button', { name: t('assistant.input.send.tooltip'), exact: true });
  }

  /** The microphone: speaking a question into the box. */
  get micButton() {
    return this.host.getByRole('button', { name: t('assistant.dictation.button'), exact: true });
  }

  /** The bars that move with the voice. */
  get wave() {
    return this.host.getByTestId('la-dictation-wave');
  }

  /** The height of the tallest bar. */
  async waveHeight() {
    return this.wave.evaluate((el) => Math.max(...[...el.children].map((bar) => bar.getBoundingClientRect().height)));
  }

  /** The word shown while the microphone is open. */
  get listening() {
    return this.host.getByTestId('la-dictation-listening');
  }

  get dictationProblem() {
    return this.host.getByTestId('la-dictation-problem');
  }

  get dictationNotice() {
    return this.host.getByTestId('la-dictation-notice');
  }

  /** What screen readers are told about dictation. */
  get dictationStatus() {
    return this.host.getByTestId('la-dictation-status');
  }

  /** Type a question and send it with Enter, without waiting for an answer. */
  async send(text) {
    await this.input.fill(text);
    await this.input.press('Enter');
  }

  /** Send a question and wait until its answer is shown. */
  async ask(text) {
    const before = await this.answers.count();
    await this.send(text);
    await expect(this.answers).toHaveCount(before + 1, { timeout: ANSWER_TIMEOUT_MS });
  }

  // Login prompt (shown in place of the text box once the free answers are used)

  get loginPrompt() {
    return this.host.locator(LOGIN_PROMPT);
  }

  get loginPromptText() {
    return this.loginPrompt.getByText(t('assistant.anon.limit_reached'), { exact: true });
  }

  /** Wait until the prompt has finished appearing (it rises into place), so it can be measured. */
  async waitForLoginPromptSettled() {
    await this.loginPrompt.evaluate((el) =>
      Promise.all(el.getAnimations({ subtree: true }).map((animation) => animation.finished))
    );
  }

  /** Links or buttons of the widget's own inside the prompt (not the host's options). */
  get loginPromptControls() {
    return this.loginPrompt.locator('a, button');
  }

  /**
   * The host page's sign-up options for the prompt: its own elements, children
   * of <lc-chatbot> in the `signup-options` slot, not inside the shadow root.
   */
  get hostSignupOptions() {
    return this.page.locator('lc-chatbot > [slot="signup-options"]');
  }

  /** Act as the host page: put a sign-up button in the prompt's slot. */
  /**
   * The sizes the widget passes to the host's options (CSS variables inherited through
   * the slot): '' when unset, so the host's own defaults apply.
   */
  async hostSignupOptionSizes() {
    return this.hostSignupOptions.evaluate((el) => {
      const style = getComputedStyle(el);
      const value = (name) => style.getPropertyValue(name).trim();
      return {
        circle: value('--lc-signup-option-size'),
        icon: value('--lc-signup-icon-size'),
        appleIcon: value('--lc-signup-apple-icon-size'),
      };
    });
  }

  async addHostSignupOptions({ featureName } = {}) {
    await this.host.evaluate((host, name) => {
      const options = document.createElement('div');
      options.slot = 'signup-options';
      options.innerHTML = '<button type="button">Sign up</button>';
      if (name) options.querySelector('button').dataset.featureName = name;
      options.querySelector('button').addEventListener('click', () => {
        window.hostSignupClicks = (window.hostSignupClicks || 0) + 1;
      });
      host.append(options);
    }, featureName);
  }

  /** How many times the host's sign-up button was clicked. */
  async hostSignupClicks() {
    return this.page.evaluate(() => window.hostSignupClicks || 0);
  }

  /** Whether keyboard focus (followed into shadow roots) is inside the login prompt. */
  async isFocusInsideLoginPrompt() {
    return this.page.evaluate((selector) => {
      let el = document.activeElement;
      while (el?.shadowRoot?.activeElement) {
        el = el.shadowRoot.activeElement;
      }
      return !!el?.closest(selector);
    }, LOGIN_PROMPT);
  }

  // Chat history

  get historyButton() {
    return this.host.locator('.history-btn');
  }

  get historyPanel() {
    return this.host.getByRole('complementary', { name: t('assistant.header.history.aria') });
  }

  get historyConversations() {
    return this.historyPanel.locator('.history-row');
  }

  async openHistory() {
    await this.historyButton.click();
    await expect(this.historyPanel).toBeVisible();
  }

  // More options menu

  get menu() {
    return this.host.getByRole('menu');
  }

  get menuItems() {
    return this.menu.getByRole('menuitem');
  }

  get newChatMenuItem() {
    // By role and name: its click label (data-feature-name) is absent while locked.
    return this.menu.getByRole('menuitem', { name: t('assistant.menu.restart.aria') });
  }

  async openMoreOptions() {
    await this.host.getByRole('button', { name: t('assistant.header.moreOptions'), exact: true }).click();
    await expect(this.menu).toBeVisible();
  }

  async startNewChat() {
    await this.openMoreOptions();
    await this.newChatMenuItem.click();
  }

  async startChatFromHistory() {
    await this.historyPanel.getByRole('button', { name: t('assistant.history.header.new.aria'), exact: true }).click();
  }

  get tooltip() {
    return this.page.locator('[data-testid="la-tooltip"]');
  }

  // Errors

  get alerts() {
    return this.host.getByRole('alert');
  }

  get retryButtons() {
    return this.host.getByRole('button', { name: t('assistant.messages.retry') });
  }

  get failedMessages() {
    return this.messageList.locator('.message.failed');
  }

  // Deep research

  /** The host changes who is signed in without reloading the page; '' is signed out. */
  async setUserId(userId) {
    await this.host.evaluate((el, value) => el.setAttribute('user-id', value), userId);
  }

  get researchChip() {
    return this.host.getByRole('button', { name: t('assistant.research.mode'), exact: true });
  }

  /** The run shown in the conversation (the last one). */
  get research() {
    return this.host.locator('.research-run').first();
  }

  get researchHeading() {
    return this.research.locator('[data-research-heading]').first();
  }

  /** What the run's card says it is doing: in its heading, or in the line under it. */
  heading(key) {
    return this.research.getByText(t(`assistant.research.${key}`), { exact: true }).first();
  }

  /** A button or link-like action of the research block or the composer, by its copy. */
  researchButton(key) {
    return this.host.getByRole('button', { name: t(`assistant.research.${key}`), exact: true });
  }

  /** A line of research copy, without values to fill in. */
  researchText(key) {
    return this.host.getByText(t(`assistant.research.${key}`), { exact: true });
  }

  get researchStatus() {
    return this.host.getByTestId('la-research-status');
  }

  get researchSteps() {
    return this.research.locator('.progress-trail-list').last().getByRole('listitem');
  }

  /** The one step under way, and a button to all of them. */
  async showSteps() {
    await this.research.getByRole('button', { name: /^All steps/ }).click();
  }

  get openReportButton() {
    return this.researchButton('report.open');
  }

  /** Open the finished report over the chat. */
  async readReport() {
    await this.openReportButton.click();
  }

  get reportBack() {
    return this.researchButton('report.back');
  }

  /** The numbers in the report's text, each a link to its source. */
  get citations() {
    return this.report.locator('a.cite');
  }

  /** A part of the report that opens and closes: 'notfound' or 'sources'. */
  reportFold(name) {
    const title = name === 'sources' ? /^Sources \(\d+\)$/ : t(`assistant.research.report.${name}`);
    return this.report.getByRole('button', { name: title });
  }

  /** The switches of where to search, on the plan. */
  searchSwitch(name) {
    return this.research.getByRole('checkbox', { name: t(`assistant.research.choice.${name}`) });
  }

  /** A button of the row that jumps between the report's sections. */
  reportSection(key) {
    return this.host.getByRole('navigation', { name: t('assistant.research.report.nav') })
      .getByRole('button', { name: t(`assistant.research.${key}`), exact: true });
  }

  // A research on the person's own AI account

  /** Start on the account the wallet names. */
  ownAccountButton(account) {
    return this.research.getByRole('button', {
      name: t('assistant.research.wallet.start').replace('{account}', account), exact: true
    });
  }

  /** A line about the person's own account, with its name filled in. */
  walletText(key, account = 'Claude') {
    return this.research.getByText(t(`assistant.research.wallet.${key}`).replace('{account}', account));
  }

  get planEditor() {
    return this.research.getByRole('textbox', { name: t('assistant.research.edit.label') });
  }

  get report() {
    return this.host.getByRole('article');
  }

  get footer() {
    return this.host.locator('footer');
  }

  /** The bordered box around the text box and its buttons (only with deep research). */
  get composerBox() {
    return this.footer.locator('.composer-box');
  }

  /** The button in Send's place while something can be stopped. */
  stopButton(key = 'assistant.research.stop') {
    return this.footer.getByRole('button', { name: t(key), exact: true });
  }

  /** Ask a question in research mode. */
  async askResearch(text) {
    await this.researchChip.click();
    await this.send(text);
  }

  async setInterfaceLanguage(lang) {
    await this.host.evaluate((el, value) => el.setAttribute('interface-lang', value), lang);
  }
}
