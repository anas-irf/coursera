/**
 * The front door of the deployment (a Cloudflare Worker): one address for the app, its API and its
 * uploads.
 *
 *   /api/*, /ws/*     the Django application at BACKEND_ORIGIN
 *   /media/*          the uploads, from the R2 bucket MEDIA
 *   everything else   the React build (ASSETS): its files, which Cloudflare answers without starting
 *                     this code (wrangler.jsonc), and the start page for the pages of the app
 *
 * One address is what lets visitors stay signed in: the session cookies are SameSite=Lax, so the
 * browser sends them only to the site that set them.  docs/DEPLOYMENT.md describes the whole set-up.
 */

// a hand-in may have 50 MB (apps/assessments/services/assignments.py); the rest is for the form around it
const MAX_BODY_BYTES = 60 * 1024 * 1024;

// The folders of the bucket anybody may read.  What students hand in (assignment_uploads/) is not one
// of them: the API gives those files out, after checking who is asking.
const PUBLIC_FOLDERS = ['certificates', 'course_previews', 'course_thumbnails', 'lectures', 'profiles'];

// What a browser may open, by extension.  Everything else is downloaded: an uploaded web page (or an
// SVG, which can carry scripts) would otherwise run as a page of this site, with the session of
// whoever opens it.
const TYPES = {
  gif: 'image/gif',
  jpeg: 'image/jpeg',
  jpg: 'image/jpeg',
  png: 'image/png',
  webp: 'image/webp',
  m4v: 'video/mp4',
  mov: 'video/quicktime',
  mp4: 'video/mp4',
  webm: 'video/webm',
  srt: 'text/plain; charset=utf-8',
  vtt: 'text/vtt; charset=utf-8',
  markdown: 'text/plain; charset=utf-8',
  md: 'text/plain; charset=utf-8',
  txt: 'text/plain; charset=utf-8',
  pdf: 'application/pdf',
};

/** An error in the format of the API, which the app knows how to show. */
const refuse = (status, code, error, headers = {}) => Response.json({ error, code }, { status, headers });

/** Pass a request on to Django, with what it cannot know by itself: who is asking, and where. */
async function forward(request, env) {
  if (Number(request.headers.get('Content-Length')) > MAX_BODY_BYTES) {
    return refuse(413, 'too_large', 'That is too large: this site accepts up to 60 MB at a time.');
  }
  const { host, pathname, search } = new URL(request.url);
  const target = new URL(env.BACKEND_ORIGIN);
  target.pathname = pathname;
  target.search = search;

  const forwarded = new Request(target, request);
  // always set, so that a visitor cannot send these headers (apps/core/edge.py)
  forwarded.headers.set('X-Edge-Secret', env.EDGE_SECRET || '');
  forwarded.headers.set('X-Edge-Client-IP', request.headers.get('CF-Connecting-IP') || '');
  forwarded.headers.set('X-Forwarded-Host', host);
  try {
    // a WebSocket is passed on the same way: the answer carries the socket
    return await fetch(forwarded, { redirect: 'manual' });
  } catch (error) {
    console.error('The backend cannot be reached:', error);
    return refuse(502, 'backend_unreachable', 'The server cannot be reached right now. Please try again in a minute.');
  }
}

/** The key in the bucket of an upload anybody may read, else null. */
function publicKey(pathname) {
  let key;
  try {
    key = decodeURIComponent(pathname.slice(1)); // media/profiles/ada.png
  } catch {
    return null;
  }
  const [, folder, ...name] = key.split('/');
  return PUBLIC_FOLDERS.includes(folder) && name.join('/') ? key : null;
}

/** The answer to a request for a part that begins behind the end of the file. */
const noSuchPart = (size) => new Response(null, { status: 416, headers: { 'Content-Range': `bytes */${size}` } });

/** An upload, whole or the part a video player asks for. */
async function upload(request, env, pathname) {
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    return refuse(405, 'method_not_allowed', 'Uploads can only be read here.', { Allow: 'GET, HEAD' });
  }
  const key = publicKey(pathname);
  const asked = request.headers;
  const first = Number(/^bytes=(\d+)-/.exec(asked.get('Range'))?.[1]); // where the part begins, or NaN
  let object = null;
  try {
    if (key && request.method === 'HEAD') object = await env.MEDIA.head(key);
    else if (key) object = await env.MEDIA.get(key, { onlyIf: asked, range: asked });
  } catch (error) {
    // the bucket may refuse a part that begins behind the end; every other failure is its own
    const stored = first >= 0 ? await env.MEDIA.head(key) : null;
    if (stored && first >= stored.size) return noSuchPart(stored.size);
    throw error;
  }
  if (!object) return refuse(404, 'not_found', 'There is no such file.');

  const type = TYPES[key.split('.').pop().toLowerCase()];
  const headers = new Headers({
    'Accept-Ranges': 'bytes',
    'Cache-Control': 'public, max-age=3600',
    'Content-Type': type || 'application/octet-stream',
    ETag: object.httpEtag,
    'Last-Modified': object.uploaded.toUTCString(),
    'X-Content-Type-Options': 'nosniff',
  });
  if (!type) headers.set('Content-Disposition', 'attachment');

  if (request.method === 'HEAD') {
    headers.set('Content-Length', String(object.size));
    return new Response(null, { headers });
  }
  if (!object.body) {
    // a condition of the request does not hold: the browser's copy is still good, or the file has changed
    const fresh = asked.has('If-None-Match') || asked.has('If-Modified-Since');
    return new Response(null, { status: fresh ? 304 : 412, headers });
  }
  if (first >= object.size) return noSuchPart(object.size); // the bucket sent the whole file instead
  if (asked.has('Range') && object.range) {
    const { suffix, offset = Math.max(object.size - suffix, 0), length = object.size - offset } = object.range;
    headers.set('Content-Length', String(length));
    headers.set('Content-Range', `bytes ${offset}-${offset + length - 1}/${object.size}`);
    return new Response(object.body, { status: 206, headers });
  }
  headers.set('Content-Length', String(object.size));
  return new Response(object.body, { headers });
}

/** A path that is no file of the build. */
function page(request, env, pathname) {
  // A page opened before the last release asks for a script of its own build, which is gone.  The
  // start page would be the wrong answer, and the browser would keep it as that script for a year
  // (public/_headers).
  if (/\.\w+$/.test(pathname)) {
    return new Response('Not found', { status: 404, headers: { 'Cache-Control': 'no-store' } });
  }
  return env.ASSETS.fetch(new Request(new URL('/', request.url), request));
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    if (pathname.startsWith('/api/') || pathname.startsWith('/ws/')) return forward(request, env);
    if (pathname.startsWith('/media/')) return upload(request, env, pathname);
    return page(request, env, pathname);
  },
};
