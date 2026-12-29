// Run against a generated application. Each test uses its own SQLite file.
const {test, expect} = require('playwright/test');
const {execFileSync, spawn} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const net = require('node:net');
const os = require('node:os');

test.use({actionTimeout:5000, viewport: {width: 320, height: 820}});
let scratch, app;

test.beforeAll(() => {
  test.setTimeout(360000);
  scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'leaves-editor-'));
  app = process.env.LEAVES_EDITOR_APP || path.join(scratch, 'blog');
  if (process.env.LEAVES_EDITOR_APP) return;
  const cli = path.resolve(__dirname, '../leaves');
  execFileSync(cli, ['new', app]);
  for (const args of [
    ['g', 'scaffold', 'Post', 'title:string:unique', 'body:rich_text'],
    ['g', 'scaffold', 'Comment', 'post:references', 'body:rich_text'],
    ['g', 'routes', 'Post', 'Comment'],
    ['g', 'nested', 'Post', 'Comment', '--allow-destroy'],
    ['assets:precompile'], ['build']
  ]) execFileSync(cli, args, {cwd: app});
});

test.afterAll(() => fs.rmSync(scratch, {recursive:true, force:true}));

async function run(page, check) {
  const socket = net.createServer();
  await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
  const port = socket.address().port;
  await new Promise(resolve => socket.close(resolve));
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith('LEAVES_')));
  env.PORT = String(port);
  env.LEAVES_DATABASE = path.join(scratch, port + '.sqlite3');
  execFileSync('./app-server', ['db:prepare'], {cwd:app, env});
  const proc = spawn('./app-server', [], {cwd:app, env});
  const base = 'http://127.0.0.1:' + port;
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => { if (r.status() >= 400 && r.status() !== 422) errors.push(r.url()); });
  try {
    await expect.poll(() => page.request.get(base + '/up').then(r => r.status()).catch(() => 0)).toBe(200);
    await check(base);
    expect(errors).toEqual([]);
  } finally {
    if (proc.exitCode === null) {
      const stopped = new Promise(resolve => proc.once('exit', resolve));
      proc.kill('SIGTERM');
      await stopped;
    }
  }
}

test('server errors identify both controls and preserve a nested correction', async ({page}) => {
  await run(page, async base => {
    await page.goto(base + '/posts/new');
    const submit = async () => {
      const result = page.waitForResponse(r => r.request().method() === 'POST' && r.url() === base + '/posts');
      await page.locator("form[action='/posts']").evaluate(form => form.submit());
      expect((await result).status()).toBe(422);
      await page.waitForURL(base + '/posts');
    };
    await submit();
    const title = page.locator('[name=title]');
    const editor = page.locator('.rich-input').first();
    await expect(title).toHaveAttribute('aria-errormessage', 'invalid-title');
    await expect(editor).toHaveAttribute('aria-errormessage', 'invalid-body');
    await expect(editor).toHaveAttribute('aria-invalid', 'true');
    await expect(page.locator('#invalid-body')).toHaveText('Enter a value.');
    await title.fill('At the lake');
    await editor.fill('Heading home');
    await page.locator('[data-add]').click();
    await submit();
    const child = page.locator('fieldset .rich-input');
    await expect(child).toHaveAttribute('aria-invalid', 'true');
    const key = await child.getAttribute('aria-errormessage');
    expect(key).toMatch(/^invalid-comments_attributes\[\d+\]\[body\]$/);
    await expect(page.locator('[id="' + key + '"]')).toHaveText('Enter a value.');
    await expect(title).toHaveValue('At the lake');
    await expect(editor).toHaveText('Heading home');
    expect(await (await page.request.get(base + '/posts')).json()).toEqual([]);
    await child.fill('On foot');
    await page.getByRole('button',{name:'Save'}).click();
    await expect(page).toHaveURL(base + '/posts/1');
    const rows = await (await page.request.get(base + '/posts/1/comments')).json();
    expect(rows.map(row => row.body)).toEqual(['On foot']);
  });
});

test('visual edits, text-only paste, source mode, undo, validation and nested records', async ({page}) => {
  await run(page, async base => {
    await page.goto(base + '/posts/new');
    const box = page.locator('.rich-input').first();
    const source = page.locator('textarea[name=body]');
    const tool = name => page.getByRole('button',{name,exact:true}).first().click();
    await expect(box).toBeVisible();
    await page.locator('[name=title]').fill('Lake');
    await tool('Save');
    await expect(page.getByRole('alert')).toHaveText('Enter text.');
    await box.click();
    await page.keyboard.type('Day');
    await page.keyboard.press('ControlOrMeta+a');
    await expect.poll(() => page.evaluate(() => getSelection().toString())).toBe('Day');
    await tool('Bold');
    await expect(source).toHaveValue('**Day**');
    await page.keyboard.press('ControlOrMeta+i');
    await expect(source).toHaveValue('**__Day__**');
    await tool('Undo');
    await expect(source).toHaveValue('**Day**');
    await tool('Redo');
    await expect(source).toHaveValue('**__Day__**');
    await tool('Heading');
    await page.keyboard.press('ArrowRight');
    await page.keyboard.press('Enter');
    await tool('Bulleted list');
    await page.keyboard.type('Water');
    await page.keyboard.press('Enter');
    await page.keyboard.insertText('İz 🐾');
    await page.keyboard.press('Enter');
    await page.keyboard.press('Enter');
    await tool('Quote');
    const literal = '<em>Lake</em> **plain**';
    await box.evaluate((node, text) => {
      const data = new DataTransfer();
      data.setData('text/plain', text);
      data.setData('text/html', '<em>Lake</em>');
      node.dispatchEvent(new ClipboardEvent('paste', {clipboardData:data, bubbles:true, cancelable:true}));
    }, literal);
    await expect(box).toContainText(literal);
    const value = '## **__Day__**\n- Water\n- İz 🐾\n> <em>Lake</em> \\*\\*plain\\*\\*';
    await expect(source).toHaveValue(value);
    await tool('Source');
    await expect(source).toBeVisible();
    await source.fill(value + '\n~~Ice~~ and `**raw**`');
    await tool('Source');
    await expect(box.locator('s')).toHaveText('Ice');
    await expect(box.locator('code')).toHaveText('**raw**');
    await expect(box.locator('em')).toHaveCount(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
    await page.locator('[data-add]').click();
    const child = page.locator('fieldset .rich-input');
    await expect(child).toBeFocused();
    await page.keyboard.press('ControlOrMeta+b');
    await page.keyboard.type('Nest');
    await expect(page.locator('fieldset textarea')).toHaveValue('**Nest**');
    await tool('Save');
    await expect(page).toHaveURL(base + '/posts/1');
    await expect(page.locator('dd h2 strong em')).toHaveText('Day');
    await expect(page.locator('dd li')).toHaveText(['Water','İz 🐾']);
    await expect(page.locator('dd blockquote')).toHaveText(literal);
    await expect(page.locator('dd blockquote em')).toHaveCount(0);
    await expect(page.locator('dd s')).toHaveText('Ice');
    const saved = await (await page.request.get(base + '/posts/1')).json();
    expect(saved.body).toBe(value + '\n~~Ice~~ and `**raw**`');
    const comments = await (await page.request.get(base + '/comments')).json();
    expect(comments.map(x => x.body)).toEqual(['**Nest**']);
    await page.goto(base + '/posts/1/comments/1/edit');
    await expect(box.locator('strong')).toHaveText('Nest');
    await page.goto(base + '/posts/1/edit');
    await expect(box.locator('strong em')).toHaveText('Day');
    await box.click();
    await page.keyboard.press('ControlOrMeta+a');
    await page.keyboard.type('Revised');
    await page.locator('form').evaluate(form => form.reset());
    await expect(box.locator('strong em')).toHaveText('Day');
    await page.locator('[data-add]').click();
    await page.keyboard.press('ControlOrMeta+i');
    await page.keyboard.type('New reply');
    await page.locator('[name=title]').fill('   ');
    await tool('Save');
    await expect(page.getByRole('alert').first()).toBeVisible();
    await expect(box.locator('strong em')).toHaveText('Day');
    await expect(child.locator('em')).toHaveText('New reply');
    expect(await (await page.request.get(base + '/comments')).json()).toEqual(comments);
  });
});

test('partial selections, literal delimiters, line breaks and clipboard history', async ({page}) => {
  await run(page, async base => {
    await page.goto(base + '/posts/new');
    await page.locator('[name=title]').fill('Words');
    const box = page.locator('.rich-input').first();
    const source = page.locator('textarea[name=body]');
    const tool = name => page.getByRole('button',{name,exact:true}).first().click();
    await box.click();
    await page.keyboard.type('red blue');
    for (let i = 0; i < 4; i++) await page.keyboard.press('Shift+ArrowLeft');
    await tool('Italic');
    await expect(source).toHaveValue('red __blue__');
    await tool('Inline code');
    await expect(source).toHaveValue('red `blue`');
    await page.keyboard.press('ArrowRight');
    await page.keyboard.press('Enter');
    await page.keyboard.insertText('## literal');
    await page.keyboard.press('Backspace');
    await expect(source).toHaveValue('red `blue`\n\\## litera');
    await page.keyboard.press('ControlOrMeta+z');
    await expect(source).toHaveValue('red `blue`\n\\## literal');
    await page.keyboard.press('ControlOrMeta+Shift+z');
    await expect(source).toHaveValue('red `blue`\n\\## litera');
    await page.keyboard.press('Enter');
    await page.keyboard.insertText('two \\ paths ` & <label> **');
    await tool('Save');
    await expect(page.locator('dd code')).toHaveText('blue');
    await expect(page.locator('dd h2')).toHaveCount(0);
    await page.goto(base + '/posts/1/edit');
    await expect(box).toHaveText('red blue\n## litera\ntwo \\ paths ` & <label> **');
    await box.click();
    await page.keyboard.press('ControlOrMeta+a');
    await page.keyboard.press('Backspace');
    await expect(source).toHaveValue('');
    await tool('Save');
    await expect(page.getByRole('alert')).toHaveText('Enter text.');
  });
});

test('create, edit and remove links without submitting the record from the dialog', async ({page}) => {
  await run(page, async base => {
    await page.goto(base + '/posts/new');
    await page.locator('[name=title]').fill('Directions');
    const box = page.locator('.rich-input').first();
    const source = page.locator('textarea[name=body]');
    const tool = name => page.getByRole('button',{name,exact:true}).first().click();
    const address = page.getByRole('textbox',{name:'Link address'});
    const target = 'https://example.org:8443/a_(b)?x=1&y=2#map';
    await box.click();
    await page.keyboard.insertText('İz [1]');
    await page.keyboard.press('ControlOrMeta+a');
    await tool('Bold');
    await page.keyboard.press('ControlOrMeta+k');
    for (const invalid of ['javascript:alert(1)', '//example.com', '/\\other', 'https://', 'http://user@host', '/a b', 'https://host:65536', '/unclosed(']) {
      await address.fill(invalid);
      await address.press('Enter');
      await expect(address).toHaveAttribute('aria-invalid','true');
      await expect(page.getByRole('alert')).toBeVisible();
    }
    await expect(page).toHaveURL(base + '/posts/new');
    await address.press('Escape');
    await expect(box).toBeFocused();
    await tool('Link');
    await address.fill(target);
    await tool('Apply');
    const value = '[**İz \\[1\\]**](' + target + ')';
    await expect(source).toHaveValue(value);
    await expect(box.locator('.rich-target strong')).toHaveText('İz [1]');
    await page.keyboard.press('ArrowRight');
    await page.keyboard.press('ArrowLeft');
    await tool('Link');
    await expect(address).toHaveValue(target);
    await address.fill('/posts');
    await address.press('Enter');
    await expect(source).toHaveValue(value.replace(target,'/posts'));
    await tool('Link');
    await tool('Remove link');
    await expect(box.locator('.rich-target')).toHaveCount(0);
    await tool('Undo');
    await tool('Undo');
    await expect(source).toHaveValue(value);
    await tool('Source');
    await tool('Source');
    await expect(box.locator('.rich-target')).toHaveAttribute('title', target);
    await tool('Save');
    await expect(page.locator('dd a')).toHaveAttribute('href',target);
    await expect(page.locator('dd a strong')).toHaveText('İz [1]');
    await page.goto(base + '/posts/1/edit');
    await expect(box.locator('.rich-target')).toHaveText('İz [1]');
    await expect(source).toHaveValue(value);
    await box.focus();
    await page.keyboard.press('ControlOrMeta+a');
    await page.keyboard.press('ArrowRight');
    await page.keyboard.press('Enter');
    await tool('Link');
    await address.fill('/posts');
    await address.press('Enter');
    await page.keyboard.insertText(' [plain](/literal)');
    await expect(box.locator('.rich-target')).toHaveCount(2);
    await tool('Save');
    await expect(page.locator('dd a')).toHaveText(['İz [1]','/posts']);
    await expect(page.locator('dd').last()).toContainText('[plain](/literal)');
    await page.locator('dd a[href="/posts"]').click();
    await expect(page).toHaveURL(base + '/posts');
  });
});

test('links in a nested record survive parent submission and source changes', async ({page}) => {
  await run(page, async base => {
    await page.goto(base + '/posts/new');
    await page.locator('[name=title]').fill('Links');
    await page.locator('.rich-input').first().fill('Maps');
    await page.locator('[data-add]').click();
    const child = page.locator('fieldset .rich-editor');
    await page.keyboard.insertText('West');
    await page.keyboard.press('ControlOrMeta+a');
    await child.getByRole('button',{name:'Link',exact:true}).click();
    await page.getByRole('textbox',{name:'Link address'}).fill('/posts/1');
    await page.getByRole('button',{name:'Apply',exact:true}).click();
    await child.getByRole('button',{name:'Source'}).click();
    await expect(child.locator('textarea')).toHaveValue('[West](/posts/1)');
    await child.locator('textarea').fill('**[West](/posts/1)** [East](javascript:alert(1)) `[code](/posts)`');
    await child.getByRole('button',{name:'Source'}).click();
    await expect(child.locator('.rich-target')).toHaveText('West');
    await expect(child.locator('code')).toHaveText('[code](/posts)');
    await page.getByRole('button',{name:'Save'}).click();
    await expect(page).toHaveURL(base + '/posts/1');
    await page.goto(base + '/posts/1/comments/1');
    await expect(page.locator('dd a')).toHaveText('West');
    await expect(page.locator('dd strong a')).toHaveAttribute('href','/posts/1');
    await expect(page.locator('dd code')).toHaveText('[code](/posts)');
  });
});

test('insert an image and a file, retry a failed save and detach with undo', async ({page}) => {
  await run(page, async base => {
    await page.goto(base + '/posts/new');
    const box = page.locator('.rich-input').first();
    const field = page.locator('textarea[name=body]');
    const title = page.locator('[name=title]');
    const save = () => page.getByRole('button',{name:'Save',exact:true}).click();
    const file = {name:'guide.txt', mimeType:'text/plain', buffer:Buffer.from('Draft instructions')};
    const png = await page.evaluate(() => {
      const canvas = document.createElement('canvas');
      canvas.width = 960;
      canvas.height = 480;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = 'rgba(28,117,191,0.5)';
      ctx.fillRect(0,0,960,480);
      return canvas.toDataURL().split(',')[1];
    });
    const image = {name:'pond.png', mimeType:'image/png', buffer:Buffer.from(png,'base64')};
    const choose = async files => {
      const chooser = page.waitForEvent('filechooser');
      await page.getByRole('button',{name:'Attach files'}).first().click();
      await (await chooser).setFiles(files);
    };
    await box.click();
    await page.keyboard.insertText('Report ');
    await choose([{...file,buffer:Buffer.alloc(524289)}]);
    await expect(page.getByRole('alert')).toContainText('512 KiB');
    await expect(field).toHaveValue('Report ');
    await choose([image,file]);
    await expect(box.locator('.rich-attachment')).toHaveCount(2);
    await expect(box.getByRole('img',{name:'pond.png'})).toBeVisible();
    await expect(box.locator('img')).toHaveAttribute('src',/\?variant=thumb$/);
    await expect.poll(() => box.locator('img').evaluate(el => [el.naturalWidth,el.naturalHeight])).toEqual([160,80]);
    await page.keyboard.insertText(' End');
    const source = await field.inputValue();
    expect(source).toMatch(/^Report !\[pond\.png\]\(\/_leaves\/embeds\/posts\/i[a-f0-9]{64}\)!\[guide\.txt\]\(\/_leaves\/embeds\/posts\/f[a-f0-9]{64}\) End$/);
    await title.fill('   ');
    await save();
    await expect(page.getByRole('alert').first()).toBeVisible();
    await expect(field).toHaveValue(source);
    await expect(box.locator('.rich-attachment')).toHaveCount(2);
    await title.fill('Lake');
    await save();
    await expect(page).toHaveURL(base + '/posts/1');
    await expect(page.locator('dd .rich-file span')).toHaveText(['pond.png','guide.txt']);
    await expect(page.locator('dd img')).toHaveAttribute('alt','pond.png');
    const original = await page.locator('dd a.rich-file').first().getAttribute('href');
    await expect(page.locator('dd img')).toHaveAttribute('src',original + '?variant=preview');
    await expect.poll(() => page.locator('dd img').evaluate(el => [el.naturalWidth,el.naturalHeight])).toEqual([720,360]);
    const originalDownload = page.waitForEvent('download');
    await page.locator('dd img').click();
    const photo = await originalDownload;
    expect(photo.suggestedFilename()).toBe(image.name);
    expect(fs.readFileSync(await photo.path())).toEqual(image.buffer);
    const target = await page.locator('dd a.rich-file').last().getAttribute('href');
    const download = page.waitForEvent('download');
    await page.locator('dd a.rich-file').last().click();
    const result = await download;
    expect(result.suggestedFilename()).toBe(file.name);
    expect(fs.readFileSync(await result.path())).toEqual(file.buffer);
    await page.goto(base + '/posts/1/edit');
    await page.getByRole('button',{name:'Source'}).first().click();
    await expect(field).toHaveValue(source);
    await page.getByRole('button',{name:'Source'}).first().click();
    await box.getByRole('button',{name:'Remove file guide.txt'}).click();
    await expect(box.locator('.rich-attachment')).toHaveCount(1);
    await page.keyboard.press('ControlOrMeta+z');
    await expect(field).toHaveValue(source);
    await page.keyboard.press('ControlOrMeta+Shift+z');
    expect((await page.request.get(base+target)).status()).toBe(200);
    await save();
    await expect(page.locator('dd .rich-file')).toHaveCount(1);
    expect((await page.request.get(base+target)).status()).toBe(404);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  });
});

test('nested rich files survive source mode and submit with their own record', async ({page}) => {
  await run(page, async base => {
    await page.goto(base + '/posts/new');
    await page.locator('[name=title]').fill('Field trip');
    await page.locator('.rich-input').first().fill('Rain');
    await page.locator('[data-add]').click();
    const child = page.locator('fieldset');
    await child.locator('input[type=file]').setInputFiles({name:'log.txt',mimeType:'text/plain',buffer:Buffer.from('dawn')});
    await expect(child.locator('.rich-attachment')).toHaveCount(1);
    await child.getByRole('button',{name:'Source'}).click();
    const value = await child.locator('textarea').inputValue();
    expect(value).toMatch(/^!\[log\.txt\]\(\/_leaves\/embeds\/comments\/f[a-f0-9]{64}\)$/);
    await child.getByRole('button',{name:'Source'}).click();
    await page.getByRole('button',{name:'Save',exact:true}).click();
    await expect(page).toHaveURL(base + '/posts/1');
    await page.goto(base + '/posts/1/comments/1');
    await expect(page.locator('dd a.rich-file')).toHaveText('log.txt');
    await page.goto(base + '/posts/1/comments/1/edit');
    await expect(page.locator('.rich-attachment')).toHaveCount(1);
    await expect(page.locator('textarea')).toHaveValue(value);
  });
});

test.describe('Turkish controls', () => {
  test.use({locale: 'tr-TR'});
  test('select and format text', async ({page}) => {
    await run(page, async base => {
      await page.goto(base + '/posts/new');
      const box = page.locator('.rich-input');
      await box.click();
      await page.keyboard.insertText('Ölçü');
      await page.keyboard.press('ControlOrMeta+a');
      await page.getByRole('button',{name:'Kalın', exact:true}).click();
      await expect(page.locator('textarea[name=body]')).toHaveValue('**Ölçü**');
      await expect(box.locator('strong')).toHaveText('Ölçü');
      await page.getByRole('button',{name:'Bağlantı',exact:true}).click();
      await page.getByRole('textbox',{name:'Bağlantı adresi'}).fill('/posts');
      await page.getByRole('button',{name:'İptal'}).click();
      await expect(box).toBeFocused();
      await expect(box.locator('.rich-target')).toHaveCount(0);
    });
  });
});

test.describe('plain form', () => {
  test.use({javaScriptEnabled: false});
  test('keeps the original text without JavaScript', async ({page}) => {
    await run(page, async base => {
      await page.goto(base + '/posts/new');
      await page.locator('[name=title]').fill('Fallback');
      const text = '\n**Safe** __text__ <em>literal</em> [index](/posts) [bad](data:text/html,abc)';
      await page.locator('textarea[name=body]').fill(text);
      await page.getByRole('button',{name:'Save'}).click();
      await expect(page.locator('dd strong')).toHaveText('Safe');
      await expect(page.locator('dd a')).toHaveAttribute('href','/posts');
      await expect(page.locator('dd em')).toHaveText('text');
      await expect(page.locator('dd').last()).toContainText('<em>literal</em>');
      await page.goto(base + '/posts/1/edit');
      await expect(page.locator('textarea[name=body]')).toHaveValue(text);
    });
  });
});
