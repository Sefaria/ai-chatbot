/** The drawn research map: the whole research as one picture that can be moved, zoomed and kept. */
import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';
import { mockChatServer } from './support/mockChatServer.js';
import { mockResearchServer } from './support/mockResearchServer.js';
import { AssistantPage } from './pages/assistantPage.js';
import { ResearchMapView } from './pages/researchMap.js';

const { plan, events, report, sourcesRead } = JSON.parse(readFileSync(new URL('./support/mapRun.json', import.meta.url), 'utf-8'));
// Two more passages of one work, so that there is a work to open
const MORE = ['Berakhot 4a', 'Berakhot 5a'].map((ref, index) => ({
  seq: 20 + index, type: 'read', args: { ref, planLine: 1, from: { seq: 1, type: 'search' } }
}));
const RUN = { plan, report, sourcesRead, events: [...events, ...MORE] };

async function opened(page, context, lang = 'en') {
  await mockChatServer(context);
  const server = await mockResearchServer(context);
  const assistant = new AssistantPage(page);
  await assistant.logIn();
  await assistant.open();
  await assistant.askResearch('May one earn a living from Torah study?');
  server.after.start = ['done', RUN];
  await assistant.researchButton('plan.start').click();
  const map = new ResearchMapView(assistant);
  await expect(map.cardLine).toBeVisible();
  await assistant.setInterfaceLanguage(lang);
  await map.cardLine.click();
  await expect(map.title).toBeFocused();
  return { assistant, map };
}

test('the drawing is shown first, whole, inside the 300px panel', async ({ page, context }) => {
  const { map } = await opened(page, context);
  await expect(map.switchButtons).toHaveText(['Map', 'Steps', 'List']);
  await expect(map.tab('map')).toHaveAttribute('aria-pressed', 'true');
  await expect(map.figure).toBeVisible();
  for (const id of ['q', 'l1', 's1', 's4', 'p2', 'r']) await expect(map.drawn(id)).toBeVisible();
  await expect.poll(() => map.outside()).toEqual([]);
  await expect(map.drawn('s1')).toHaveAccessibleName('evening Shema time, PageIndex: 10 results, Search by meaning: 1 result');
  await expect(map.drawn('p7')).toHaveAccessibleName('Berakhot 3a, not cited');
});

test('a node tapped shows its details and lights its path; Escape gives focus back', async ({ page, context }) => {
  const { map } = await opened(page, context);
  await map.drawn('p2').click();
  await expect(map.sheetTitle).toBeFocused();
  await expect(map.sheet).toContainText('Found through: evening Shema time');
  await expect(map.drawn('p7')).toHaveClass(/faint/);
  await expect(map.drawn('s1')).not.toHaveClass(/faint/);
  await expect(map.figure.locator('path.chosen')).toHaveCount(4);
  // The chosen node is still in sight above the details
  await expect(map.drawn('p2')).toBeInViewport({ ratio: 1 });
  await page.keyboard.press('Escape');
  await expect(map.sheet).toHaveCount(0);
  await expect(map.drawn('p2')).toBeFocused();
  await expect(map.figure.locator('.faint')).toHaveCount(0);

  await page.keyboard.press('Escape');
  await expect(map.root).toHaveCount(0);
  await expect(map.cardLine).toBeFocused();
});

test('nodes are reached and used by keyboard, and the list is a step away', async ({ page, context }) => {
  const { map } = await opened(page, context);
  // Fitted a frame after it opens
  await expect.poll(() => map.view()).not.toBe('translate(0 0) scale(1)');
  const fit = await map.view();

  await map.drawn('s1').focus();
  await page.keyboard.press('Enter');
  await expect(map.sheetTitle).toHaveText('evening Shema time');
  await page.keyboard.press('Escape');
  // The details give their place back, and the drawing is fitted to it again, a frame later
  await expect(map.sheet).toHaveCount(0);
  await expect.poll(() => map.view()).toBe(fit);

  await map.viewport.focus();
  await page.keyboard.press('+');
  await page.keyboard.press('ArrowRight');
  expect(await map.view()).not.toBe(fit);
  await page.keyboard.press('0');
  expect(await map.view()).toBe(fit);

  await map.button('draw.aslist').focus();
  await page.keyboard.press('Enter');
  await expect(map.list).toBeVisible();
  await expect(map.tab('list')).toBeFocused();
});

test('passages of one work are one node with their number, opened and closed by a tap', async ({ page, context }) => {
  const { map } = await opened(page, context);
  const work = map.figure.getByRole('button', { name: 'Berakhot: 3 places, 1 cited' });
  await expect(work).toContainText('1/3');
  await expect(work).toHaveAttribute('aria-expanded', 'false');
  await expect(map.drawn('p3')).toHaveCount(0);
  await work.click();
  await expect(work).toHaveAttribute('aria-expanded', 'true');
  await expect(map.drawn('p3')).toHaveAccessibleName('Berakhot 2a, cited');
  await expect(map.drawn('p20')).toHaveAccessibleName('Berakhot 4a, not cited');
  // Its box's name closes it again
  await work.click({ position: { x: 8, y: 4 } });
  await expect(map.drawn('p3')).toHaveCount(0);
});

test('it is moved by dragging and zoomed by buttons and a pinching wheel', async ({ page, context }) => {
  const { map } = await opened(page, context);
  const fitted = await map.scale();
  await map.button('draw.zoomin').click();
  await map.button('draw.zoomin').click();
  expect(await map.scale()).toBeGreaterThan(fitted * 1.8);
  await map.button('draw.fit').click();
  expect(await map.scale()).toBe(fitted);

  // A drag that starts on a node moves the drawing and opens nothing
  const before = await map.view();
  const node = await map.drawn('s1').boundingBox();
  await page.mouse.move(node.x + 5, node.y + 5);
  await page.mouse.down();
  await page.mouse.move(node.x + 55, node.y + 35, { steps: 4 });
  await page.mouse.up();
  expect(await map.view()).not.toBe(before);
  await expect(map.sheet).toHaveCount(0);

  await map.button('draw.fit').click();
  const box = await map.viewport.boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.keyboard.down('Control');
  await page.mouse.wheel(0, -200);
  await page.keyboard.up('Control');
  await expect.poll(() => map.scale()).toBeGreaterThan(fitted * 1.5);
});

test('a mouse released outside it does not leave it panning', async ({ page, context }) => {
  const { map } = await opened(page, context);
  await map.button('draw.zoomin').click(); // once moved by hand it is not fitted again
  const before = await map.view();
  const box = await map.viewport.boundingBox();
  const [x, edge] = [box.x + box.width / 2, box.y + box.height]; // the side edges resize the panel
  // Pressed at the edge and released outside before it moved far enough to be taken
  await page.mouse.move(x, edge - 2);
  await page.mouse.down();
  await page.mouse.move(x, edge + 3);
  await page.mouse.up();
  await page.mouse.move(x, box.y + box.height / 2, { steps: 4 });
  expect(await map.view()).toBe(before);
});

test('two fingers zoom it', async ({ page, context, browserName }) => {
  test.skip(browserName !== 'chromium', 'touches are sent through the Chrome protocol');
  const { map } = await opened(page, context);
  const fitted = await map.scale();
  const box = await map.viewport.boundingBox();
  const touch = await context.newCDPSession(page);
  const [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
  const fingers = (type, spread) => touch.send('Input.dispatchTouchEvent', {
    type, touchPoints: type === 'touchEnd' ? [] : [{ x: x - spread, y, id: 0 }, { x: x + spread, y, id: 1 }]
  });
  await fingers('touchStart', 30);
  for (const spread of [40, 55, 70, 90]) await fingers('touchMove', spread);
  await fingers('touchEnd', 90);
  await expect.poll(() => map.scale()).toBeGreaterThan(fitted * 1.8);
  await expect(map.sheet).toHaveCount(0);
});

test('full screen takes the whole window, on a phone too', async ({ page, context }) => {
  await page.setViewportSize({ width: 390, height: 780 });
  const { map } = await opened(page, context);
  await map.button('full').click();
  await expect(map.root).toHaveClass(/full/);
  expect(await map.root.boundingBox()).toEqual({ x: 0, y: 0, width: 390, height: 780 });
  await expect.poll(() => map.outside()).toEqual([]);
  await page.keyboard.press('Escape');
  await expect(map.root).not.toHaveClass(/full/);
});

test('in Hebrew the question is on the right and the report on the left', async ({ page, context }) => {
  const { map } = await opened(page, context, 'he');
  await expect(map.switchButtons).toHaveText(['מפה', 'שלבים', 'רשימה']);
  const x = async (id) => (await map.drawn(id).boundingBox()).x;
  await expect.poll(async () => (await x('q')) > (await x('s1')) && (await x('s1')) > (await x('r'))).toBe(true);
});

test('the drawing is saved as a picture', async ({ page, context }) => {
  const { map } = await opened(page, context);
  const [download] = await Promise.all([page.waitForEvent('download'), map.button('draw.save').click()]);
  expect(download.suggestedFilename()).toMatch(/\.png$/);
  const file = readFileSync(await download.path());
  expect(file.subarray(1, 4).toString()).toBe('PNG');
  // Width and height, from the picture's header: sharper than the drawing's own units
  expect(file.readUInt32BE(16)).toBeGreaterThan(900);
  expect(file.readUInt32BE(20)).toBeGreaterThan(600);
  await expect(map.root.getByRole('status')).toHaveText('The picture was downloaded.');
});

test('a browser that will not make the picture is said so', async ({ page, context }) => {
  await page.addInitScript(() => { HTMLCanvasElement.prototype.toBlob = (done) => done(null); });
  const { map } = await opened(page, context);
  await map.button('draw.save').click();
  await expect(map.root.getByRole('status')).toHaveText('This browser would not make the picture.');
});

test('with forced colours the chosen path still stands out', async ({ page, context }) => {
  await page.emulateMedia({ forcedColors: 'active' });
  const { map } = await opened(page, context);
  await map.drawn('p2').click();
  await expect(map.figure.locator('path.chosen').first()).toHaveCSS('stroke', await map.systemColor('Highlight'));
  await expect(map.figure.locator('path.faint').first()).toHaveCSS('stroke', await map.systemColor('CanvasText'));
});

/** The boxes of the whole drawing's place, the drawing itself, and its controls. */
// Found by class, so that any language will do
const boxes = (map) => map.root.locator('figure.drawn').evaluate((figure) => {
  const [place, viewport, drawing, tools] = [figure, ...['.viewport', '.canvas > g > g', '.tools'].map((q) => figure.querySelector(q))]
    .map((el) => el.getBoundingClientRect());
  return { place, viewport, drawing, tools };
});

// In a narrow panel a column of controls took a fifth of the width: the drawing was 244px wide
// in the 300px panel, and 260px on a 320px phone
for (const lang of ['en', 'he']) {
  for (const [name, width, height] of [['300px panel', 1280, 720], ['320px phone', 320, 568]]) {
    test(`the controls stand under the drawing, which gets the full width: ${lang}, ${name}`, async ({ page, context }) => {
      await page.setViewportSize({ width, height });
      const { map } = await opened(page, context, lang);
      await expect.poll(async () => {
        const { place, drawing } = await boxes(map);
        return place.width - drawing.width;
      }).toBeLessThanOrEqual(20); // 56px or more short, with the column
      const { place, viewport, drawing, tools } = await boxes(map);
      expect(viewport.width).toBe(place.width);
      expect(tools.top).toBeGreaterThanOrEqual(viewport.bottom);
      expect(tools.top).toBeGreaterThanOrEqual(drawing.bottom);
      expect(await map.outside()).toEqual([]);
    });
  }
}

test('in a wide full screen the controls stay in a column beside the drawing', async ({ page, context }) => {
  const { map } = await opened(page, context);
  await map.button('full').click();
  await expect(map.root).toHaveClass(/full/);
  const { viewport, tools } = await boxes(map);
  expect(tools.left).toBeGreaterThanOrEqual(viewport.right);
  expect(tools.height).toBeGreaterThan(tools.width);
});
