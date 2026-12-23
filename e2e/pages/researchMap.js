/** Page object for the research map: how tests find things in it. Copy comes from en.json. */
import { t } from './assistantPage.js';

export class ResearchMapView {
  constructor(assistant) {
    this.host = assistant.host;
    this.root = assistant.host.locator('dialog.mapview');
  }

  /** The "research completed" line on the chat card. */
  get cardLine() {
    return this.host.locator('.research-run [data-research-map]');
  }

  /** The button under the report's title. */
  get reportButton() {
    return this.host.locator('.report [data-research-map]');
  }

  get title() {
    return this.root.getByRole('heading', { level: 3 });
  }

  /** Map and List, found by place so that any language will do. */
  get switchButtons() {
    return this.root.locator('.switch button');
  }

  button(key) {
    return this.root.getByRole('button', { name: t(`assistant.research.map.${key}`), exact: true });
  }

  get closeButton() {
    return this.root.locator('header').getByRole('button', { name: t('assistant.research.map.close'), exact: true });
  }

  get totals() {
    return this.root.locator('.totals li');
  }

  /** A card by its node: q, l1, s1, p2, r. */
  card(id) {
    return this.root.locator(`[data-node="${id}"]`);
  }

  get cards() {
    return this.root.locator('[data-node]');
  }

  get sheet() {
    return this.root.locator('.sheet');
  }

  get list() {
    return this.root.locator('.list');
  }

  get wires() {
    return this.root.locator('.wires path');
  }

  more(text) {
    return this.root.getByRole('button', { name: text });
  }

  get sheetTitle() {
    return this.sheet.getByRole('heading', { level: 4 });
  }

  /**
   * How the details' title stands: how far its text is from the start of the details, and
   * whether its text or its box meets the close button.
   */
  sheetHeading(rtl) {
    return this.sheet.evaluate((sheet, rtl) => {
      const heading = sheet.querySelector('h4');
      const range = document.createRange();
      range.selectNodeContents(heading);
      const text = range.getBoundingClientRect();
      const button = sheet.querySelector('button').getBoundingClientRect();
      const meets = (box) => box.left < button.right && box.right > button.left
        && box.top < button.bottom && box.bottom > button.top;
      const outer = sheet.getBoundingClientRect();
      const padding = parseFloat(getComputedStyle(sheet).paddingInlineStart);
      return {
        fromStart: Math.round(rtl ? outer.right - padding - text.right : text.left - outer.left - padding),
        textMeets: [...range.getClientRects()].some(meets),
        boxMeets: meets(heading.getBoundingClientRect()),
        buttonAtEnd: rtl ? button.left - outer.left < 16 : outer.right - button.right < 16
      };
    }, rtl);
  }

  /** The map's name in its header: how many lines it takes, and whether any of it is cut. */
  titleFit() {
    return this.title.evaluate((title) => ({
      lines: Math.round(title.getBoundingClientRect().height / parseFloat(getComputedStyle(title).lineHeight)),
      cut: title.scrollWidth > title.clientWidth
    }));
  }

  /** The value of a CSS system colour here, to compare with under forced colours. */
  systemColor(name) {
    return this.root.evaluate((dialog, name) => {
      const probe = dialog.appendChild(document.createElement('span'));
      probe.style.cssText = `forced-color-adjust: none; color: ${name}`;
      const value = getComputedStyle(probe).color;
      probe.remove();
      return value;
    }, name);
  }

  /** How far anything in the map is wider than its place, in pixels. */
  overflow() {
    return this.root.evaluate((dialog) => Math.max(
      ...[dialog, dialog.querySelector('.scroller')].map((box) => box.scrollWidth - box.clientWidth)
    ));
  }
}
