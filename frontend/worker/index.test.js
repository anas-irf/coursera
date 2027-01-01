// The Worker without Cloudflare: its bindings are objects of this file.  Run with `pnpm test` here
// (node --test, nothing to install).
import assert from 'node:assert/strict';
import { beforeEach, describe, mock, test } from 'node:test';

import worker from './index.js';

const SITE = 'https://learning-platform.example.workers.dev';
const VIDEO = '0123456789';

/** Just enough of an R2 bucket: conditions and ranges (one that begins behind the end is ignored). */
function bucket(files) {
  const describeFile = (key) => ({
    size: files[key].length, httpEtag: '"v1"', uploaded: new Date('2027-01-01T00:00:00Z'),
  });
  return {
    asked: [],
    async head(key) {
      this.asked.push(key);
      return key in files ? describeFile(key) : null;
    },
    async get(key, { onlyIf, range }) {
      this.asked.push(key);
      if (!(key in files)) return null;
      const object = describeFile(key);
      if (onlyIf.get('If-None-Match') === object.httpEtag) return object;
      if (onlyIf.has('If-Match') && onlyIf.get('If-Match') !== object.httpEtag) return object;
      const [, from, to] = (range.get('Range') || '').match(/^bytes=(\d*)-(\d*)$/) || [];
      if (from === undefined) return { ...object, body: files[key] };
      if (from === '') {
        const suffix = Number(to);
        return { ...object, range: { suffix }, body: files[key].slice(-suffix) };
      }
      if (Number(from) >= object.size) return { ...object, range: { offset: 0, length: object.size }, body: files[key] };
      const end = to === '' ? object.size : Number(to) + 1;
      return {
        ...object, range: { offset: Number(from), length: end - from }, body: files[key].slice(from, end),
      };
    },
  };
}

let env;
let backend;

beforeEach(() => {
  mock.restoreAll();
  backend = mock.method(globalThis, 'fetch', async () => new Response('from django'));
  env = {
    BACKEND_ORIGIN: 'https://backend.example.com',
    EDGE_SECRET: 'both-sides-know-it',
    ASSETS: { fetch: async ({ method, url }) => new Response(`${method} ${new URL(url).pathname}`) },
    MEDIA: bucket({
      'media/course_thumbnails/python basics.png': 'picture',
      'media/lectures/videos/intro.MP4': VIDEO,
      'media/lectures/videos/page.html': '<script>steal()</script>',
      'media/profiles/ada.svg': '<svg onload="steal()"/>',
      'media/assignment_uploads/1a2b/answer.pdf': 'a hand-in',
    }),
  };
});

const ask = (path, init) => worker.fetch(new Request(SITE + path, init), env);

describe('the API and the sockets', () => {
  test('a request reaches Django as it was sent, at the address of the backend', async () => {
    const response = await ask('/api/v1/learning/courses/?search=a%20b&page=2', {
      method: 'POST', body: '{"a":1}', headers: { Cookie: 'coursera_access=token', 'Content-Type': 'application/json' },
    });

    assert.equal(await response.text(), 'from django');
    const [sent, options] = backend.mock.calls[0].arguments;
    assert.equal(sent.url, 'https://backend.example.com/api/v1/learning/courses/?search=a%20b&page=2');
    assert.equal(sent.method, 'POST');
    assert.equal(await sent.text(), '{"a":1}');
    assert.equal(sent.headers.get('Cookie'), 'coursera_access=token');
    assert.equal(options.redirect, 'manual');
  });

  test('it carries the secret, the address of the visitor and the address of the site', async () => {
    await ask('/api/v1/auth/demo/', { headers: { 'CF-Connecting-IP': '203.0.113.7' } });

    const { headers } = backend.mock.calls[0].arguments[0];
    assert.equal(headers.get('X-Edge-Secret'), 'both-sides-know-it');
    assert.equal(headers.get('X-Edge-Client-IP'), '203.0.113.7');
    assert.equal(headers.get('X-Forwarded-Host'), 'learning-platform.example.workers.dev');
  });

  test('a visitor cannot send those headers', async () => {
    delete env.EDGE_SECRET;
    await ask('/api/v1/auth/demo/', {
      headers: { 'X-Edge-Secret': 'a-guess', 'X-Edge-Client-IP': '198.51.100.1', 'X-Forwarded-Host': 'evil.example' },
    });

    const { headers } = backend.mock.calls[0].arguments[0];
    assert.equal(headers.get('X-Edge-Secret'), '');
    assert.equal(headers.get('X-Edge-Client-IP'), '');
    assert.equal(headers.get('X-Forwarded-Host'), 'learning-platform.example.workers.dev');
  });

  test('the handshake of a WebSocket is passed on, and its answer comes back untouched', async () => {
    const answer = new Response('a socket');
    backend.mock.mockImplementation(async () => answer);

    const response = await ask('/ws/user/', { headers: { Upgrade: 'websocket' } });

    assert.equal(response, answer);
    const [sent] = backend.mock.calls[0].arguments;
    assert.equal(sent.url, 'https://backend.example.com/ws/user/');
    assert.equal(sent.headers.get('Upgrade'), 'websocket');
  });

  test('a body that is too large does not reach Django', async () => {
    const response = await ask('/api/v1/assessments/', {
      method: 'POST', body: 'x', headers: { 'Content-Length': String(61 * 1024 * 1024) },
    });

    assert.equal(response.status, 413);
    assert.equal((await response.json()).code, 'too_large');
    assert.equal(backend.mock.callCount(), 0);
  });

  test('a backend that cannot be reached is an error the app can show', async () => {
    mock.method(console, 'error', () => {});
    backend.mock.mockImplementation(async () => {
      throw new TypeError('connection refused');
    });

    const response = await ask('/api/v1/auth/demo/');

    assert.equal(response.status, 502);
    assert.equal((await response.json()).code, 'backend_unreachable');
  });
});

describe('the uploads', () => {
  test('a picture is shown, and kept by the browser for an hour', async () => {
    const response = await ask('/media/course_thumbnails/python%20basics.png');

    assert.equal(response.status, 200);
    assert.equal(await response.text(), 'picture');
    assert.equal(response.headers.get('Content-Type'), 'image/png');
    assert.equal(response.headers.get('Content-Length'), '7');
    assert.equal(response.headers.get('Cache-Control'), 'public, max-age=3600');
    assert.equal(response.headers.get('X-Content-Type-Options'), 'nosniff');
    assert.equal(response.headers.get('Content-Disposition'), null);
  });

  test('a file that could run scripts is downloaded, never opened', async () => {
    for (const path of ['/media/lectures/videos/page.html', '/media/profiles/ada.svg']) {
      const response = await ask(path);

      assert.equal(response.status, 200);
      assert.equal(response.headers.get('Content-Type'), 'application/octet-stream');
      assert.equal(response.headers.get('Content-Disposition'), 'attachment');
      assert.equal(response.headers.get('X-Content-Type-Options'), 'nosniff');
    }
  });

  test('what a student handed in is not public, and the bucket is not even asked', async () => {
    for (const path of ['/media/assignment_uploads/1a2b/answer.pdf', '/media/%61ssignment_uploads/1a2b/answer.pdf',
      '/media/lectures/../assignment_uploads/1a2b/answer.pdf', '/media/lectures', '/media/lectures/', '/media/%E0%A4%A']) {
      assert.equal((await ask(path)).status, 404, path);
    }
    assert.deepEqual(env.MEDIA.asked, []);
  });

  test('an escaped step up does not leave its folder', async () => {
    assert.equal((await ask('/media/lectures/%2e%2e%2fassignment_uploads/1a2b/answer.pdf')).status, 404);
  });

  test('a video player gets the part it asks for', async () => {
    const cases = {
      'bytes=2-4': ['234', 'bytes 2-4/10'],
      'bytes=7-': ['789', 'bytes 7-9/10'],
      'bytes=-2': ['89', 'bytes 8-9/10'],
      'bytes=-500': [VIDEO, 'bytes 0-9/10'],
    };
    for (const [range, [body, contentRange]] of Object.entries(cases)) {
      const response = await ask('/media/lectures/videos/intro.MP4', { headers: { Range: range } });

      assert.equal(response.status, 206);
      assert.equal(await response.text(), body);
      assert.equal(response.headers.get('Content-Range'), contentRange);
      assert.equal(response.headers.get('Content-Length'), String(body.length));
      assert.equal(response.headers.get('Content-Type'), 'video/mp4');
    }
  });

  test('a part behind the end of the file is refused with its size', async () => {
    const behind = () => ask('/media/lectures/videos/intro.MP4', { headers: { Range: 'bytes=10-' } });
    const ignored = await behind();
    env.MEDIA.get = async () => {
      throw new Error('get: The requested range is not satisfiable (10039)');
    };
    const refused = await behind();

    for (const response of [ignored, refused]) {
      assert.equal(response.status, 416);
      assert.equal(response.headers.get('Content-Range'), 'bytes */10');
    }
  });

  test('a copy that is still good is not sent again', async () => {
    const path = '/media/lectures/videos/intro.MP4';

    assert.equal((await ask(path, { headers: { 'If-None-Match': '"v1"' } })).status, 304);
    assert.equal((await ask(path, { headers: { 'If-None-Match': '"v0"' } })).status, 200);
    assert.equal((await ask(path, { headers: { 'If-Match': '"v0"' } })).status, 412);
  });

  test('a file can be asked about without reading it, and not changed', async () => {
    const head = await ask('/media/lectures/videos/intro.MP4', { method: 'HEAD' });
    assert.equal(head.status, 200);
    assert.equal(head.headers.get('Content-Length'), '10');
    assert.equal(await head.text(), '');

    const remove = await ask('/media/lectures/videos/intro.MP4', { method: 'DELETE' });
    assert.equal(remove.status, 405);
    assert.equal(remove.headers.get('Allow'), 'GET, HEAD');
  });

  test('a bucket that fails is not mistaken for a missing file or part', async () => {
    env.MEDIA.get = async () => {
      throw new Error('internal error (10001)');
    };

    await assert.rejects(ask('/media/profiles/ada.png'), /internal error/);
    const part = { headers: { Range: 'bytes=2-4' } };
    await assert.rejects(ask('/media/lectures/videos/intro.MP4', part), /internal error/);
  });
});

describe('the app', () => {
  test('a page of the app is the start page, which knows its own routes', async () => {
    for (const path of ['/', '/student/courses?tab=plus', '/apiary']) {
      assert.equal(await (await ask(path)).text(), 'GET /', path);
    }
    assert.equal(backend.mock.callCount(), 0);
  });

  test('a script of an older build is missing, and nobody remembers that', async () => {
    const response = await ask('/static/js/main.0ld.js');

    assert.equal(response.status, 404);
    assert.equal(response.headers.get('Cache-Control'), 'no-store');
  });
});
