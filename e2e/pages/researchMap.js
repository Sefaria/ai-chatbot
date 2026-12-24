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

  /** The tabs, found by place so that any language will do. */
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

  /** A tab: map (the drawing, shown first), steps (the cards) or list. */
  tab(name) {
    return this.root.locator(`.switch [data-view="${name}"]`);
  }

  async showSteps() {
    await this.tab('steps').click();
  }

  /** A card of the steps by its node: q, l1, s1, p2, r. */
  card(id) {
    return this.root.locator(`.board [data-node="${id}"]`);
  }

  get cards() {
    return this.root.locator('.board [data-node]');
  }

  // The drawing

  get figure() {
    return this.root.getByRole('figure', { name: t('assistant.research.map.draw.figure') });
  }

  drawn(id) {
    return this.root.locator(`.drawn [data-node="${id}"]`);
  }

  get drawnNodes() {
    return this.root.locator('.drawn [data-node]');
  }

  get viewport() {
    return this.root.locator('.drawn .viewport');
  }

  /** How the drawing is moved and zoomed. */
  view() {
    return this.viewport.locator('.canvas > g').getAttribute('transform');
  }

  async scale() {
    return Number((await this.view()).match(/scale\(([\d.]+)\)/)[1]);
  }

  /** The nodes that are not wholly inside the drawing's place. */
  outside() {
    return this.viewport.evaluate((box) => {
      const room = box.getBoundingClientRect();
      return [...box.querySelectorAll('[data-node]')].filter((node) => {
        const own = node.getBoundingClientRect();
        return own.left < room.left - 1 || own.right > room.right + 1 || own.top < room.top - 1 || own.bottom > room.bottom + 1;
      }).map((node) => node.dataset.node);
    });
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
      // The steps and the list scroll in one box, the drawing is moved in another
      ...[dialog, dialog.querySelector('.scroller, .drawn')].map((box) => box.scrollWidth - box.clientWidth)
    ));
  }
}
