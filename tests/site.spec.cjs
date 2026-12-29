// Start the static site with make site before this test.
const {test, expect} = require('playwright/test');

const site = process.env.LEAVES_SITE_URL || 'http://127.0.0.1:8000';
const repo = 'https://github.com/MrPeker/blood-on-the-leaves';
const badges = 'https://img.shields.io/github/**';

async function checkLinks(page) {
  await expect(page.locator('header .github')).toHaveAttribute('href', repo);
  await expect(page.locator('header .release')).toHaveAttribute('href', repo + '/releases/latest');
  await expect(page.locator('.star-count')).toBeHidden();
}

test.describe('static links', () => {
  test.use({javaScriptEnabled: false});
  test('the repository and releases are available without scripts', async ({page}) => {
    for (const path of ['/', '/docs.html']) {
      await page.goto(site + path);
      await checkLinks(page);
    }
  });
});

test('a failed badge request leaves the links and guide search usable', async ({page}) => {
  await page.route(badges, route => route.abort());
  await page.goto(site + '/docs.html');
  await checkLinks(page);
  await page.getByRole('searchbox').fill('examples/build.sh');
  await page.getByLabel('Guides').getByRole('link', {name: 'Example projects', exact: true}).click();
  await expect(page.locator('#examples')).toBeVisible();
  for (const name of ['journal', 'board']) {
    await expect(page.locator('#examples a[href="' + repo + '/tree/main/examples/' + name + '"]')).toBeVisible();
  }
});

test('only valid GitHub data updates the header', async ({page}) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  let stars = '0', tag = 'v1.2.3';
  await page.route(badges, route => {
    const url = route.request().url();
    const message = url.includes('/stars/') ? stars : tag;
    return route.fulfill({json: {message}});
  });
  await page.goto(site + '/');
  await expect(page.locator('.star-count')).toHaveText('0');
  await expect(page.locator('.release')).toHaveAttribute('href', repo + '/releases/tag/' + tag);
  stars = '999.9k';
  tag = 'v100.100.100';
  await page.goto(site + '/docs.html');
  await expect(page.locator('.star-count')).toHaveText(stars);
  await expect(page.locator('.release')).toHaveText(tag);
  for (const width of [320, 360, 390, 441, 501, 741, 768, 951, 1440]) {
    await page.setViewportSize({width, height: 800});
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    const left = await page.locator('header .identity').boundingBox();
    const right = await page.locator('header nav').boundingBox();
    expect(left.x + left.width).toBeLessThanOrEqual(right.x);
  }
  stars = 'unavailable';
  tag = 'v1.2.3/../other';
  await page.goto(site + '/', {waitUntil: 'networkidle'});
  await checkLinks(page);
  expect(errors).toEqual([]);
});
