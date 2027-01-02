// The web's functions that the Nuvio runner and its scrapers use, over the few
// that ScraperHost.kt defines. QuickJS itself has only the language.
(() => {
  "use strict";
  const native = {};
  for (const name of ["input", "print", "sleep", "wake", "url", "fetch", "read", "abort", "decode", "encode", "random", "crypto", "wasm"]) {
    native[name] = globalThis["__" + name];
    delete globalThis["__" + name];
  }
  const define = (name, value) => Object.defineProperty(globalThis, name, { value, writable: true, configurable: true, enumerable: false });

  // --- bytes -------------------------------------------------------------
  const bytesOf = (v) => {
    if (v instanceof Uint8Array) return v;
    if (ArrayBuffer.isView(v)) return new Uint8Array(v.buffer, v.byteOffset, v.byteLength);
    if (v instanceof ArrayBuffer) return new Uint8Array(v);
    throw new TypeError("Expected bytes");
  };
  // Kotlin takes and gives Int8Array; always a copy of exactly the bytes meant.
  const toNative = (v) => { const copy = bytesOf(v).slice(); return new Int8Array(copy.buffer, copy.byteOffset, copy.byteLength); };
  const fromNative = (v) => new Uint8Array(v.buffer, v.byteOffset, v.byteLength);

  class TextEncoder {
    get encoding() { return "utf-8"; }
    encode(text = "") { return fromNative(native.encode(String(text).toWellFormed())); }
  }
  class TextDecoder {
    #label; #fatal; #rest = null;
    constructor(label = "utf-8", options = {}) { this.#label = String(label); this.#fatal = !!options.fatal; }
    get encoding() { return this.#label.toLowerCase(); }
    decode(data, options = {}) {
      let bytes = data === undefined ? new Uint8Array(0) : bytesOf(data);
      if (this.#rest) { const all = new Uint8Array(this.#rest.length + bytes.length); all.set(this.#rest); all.set(bytes, this.#rest.length); bytes = all; this.#rest = null; }
      if (options.stream && /^utf-?8$/i.test(this.#label)) {
        // A character cut off at the end waits for the next part.
        let start = bytes.length - 1;
        while (start > 0 && bytes.length - start < 4 && (bytes[start] & 0xc0) === 0x80) start--;
        const lead = bytes[start], size = lead >= 0xf0 ? 4 : lead >= 0xe0 ? 3 : lead >= 0xc0 ? 2 : 1;
        if (start >= 0 && bytes.length - start < size) { this.#rest = bytes.slice(start); bytes = bytes.slice(0, start); }
      }
      return native.decode(toNative(bytes), this.#label, this.#fatal);
    }
  }
  const utf8 = (text) => new TextEncoder().encode(text);
  const fromUtf8 = (bytes) => new TextDecoder().decode(bytes);

  const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  const btoa = (data) => {
    const s = String(data), out = [];
    for (let i = 0; i < s.length; i += 3) {
      const a = s.charCodeAt(i), b = s.charCodeAt(i + 1), c = s.charCodeAt(i + 2);
      if (a > 255 || b > 255 || c > 255) throw new DOMException("The string contains characters outside of Latin1", "InvalidCharacterError");
      out.push(B64[a >> 2], B64[(a & 3) << 4 | b >> 4], i + 1 < s.length ? B64[(b & 15) << 2 | c >> 6] : "=", i + 2 < s.length ? B64[c & 63] : "=");
    }
    return out.join("");
  };
  const atob = (data) => {
    let s = String(data).replace(/[\t\n\f\r ]/g, "");
    if (s.length % 4 === 0) s = s.replace(/==?$/, "");
    if (s.length % 4 === 1 || /[^A-Za-z0-9+/]/.test(s)) throw new DOMException("Failed to decode base64", "InvalidCharacterError");
    const out = [];
    for (let i = 0, bits = 0, n = 0; i < s.length; i++) {
      bits = bits << 6 | B64.indexOf(s[i]);
      if ((n += 6) >= 8) { n -= 8; out.push(String.fromCharCode(bits >> n & 255)); bits &= (1 << n) - 1; }
    }
    return out.join("");
  };

  // --- events ------------------------------------------------------------
  class DOMException extends Error {
    #name;
    constructor(message = "", name = "Error") { super(message); this.#name = name; }
    get name() { return this.#name; }
  }
  class Event { constructor(type) { this.type = String(type); } preventDefault() {} stopPropagation() {} }
  class EventTarget {
    #listeners = new Map();
    addEventListener(type, listener, options) {
      if (!this.#listeners.has(type)) this.#listeners.set(type, new Map());
      if (listener) this.#listeners.get(type).set(listener, !!(options && options.once));
    }
    removeEventListener(type, listener) { this.#listeners.get(type)?.delete(listener); }
    dispatchEvent(event) {
      event.target = event.currentTarget = this;
      const all = [...(this.#listeners.get(event.type) ?? [])];
      if (typeof this["on" + event.type] === "function") all.unshift([this["on" + event.type], false]);
      for (const [listener, once] of all) {
        if (once) this.removeEventListener(event.type, listener);
        try { typeof listener === "function" ? listener.call(this, event) : listener.handleEvent(event); } catch (e) { console.error(e); }
      }
      return true;
    }
  }

  const limits = new WeakMap(); // signal -> the time (ms) at which it times out
  const fire = (signal, reason) => { if (!signal.aborted) { signal.aborted = true; signal.reason = reason; signal.dispatchEvent(new Event("abort")); } };
  const timedOut = () => new DOMException("Signal timed out.", "TimeoutError");
  class AbortSignal extends EventTarget {
    aborted = false; reason = undefined; onabort = null;
    throwIfAborted() { if (this.aborted) throw this.reason; }
    static abort(reason = new DOMException("The signal has been aborted", "AbortError")) { const s = new AbortSignal(); fire(s, reason); return s; }
    // No timer of its own, which would keep the run waiting for it: fetch
    // applies the time itself. Only a listener needs one.
    static timeout(ms) {
      const signal = new AbortSignal(), end = Date.now() + Number(ms), add = signal.addEventListener;
      limits.set(signal, end);
      signal.addEventListener = function (...args) {
        setTimeout(() => fire(signal, timedOut()), Math.max(0, end - Date.now()));
        signal.addEventListener = add;
        add.apply(signal, args);
      };
      return signal;
    }
    static any(signals) {
      const any = new AbortSignal();
      for (const s of signals) {
        if (s.aborted) { fire(any, s.reason); break; }
        if (limits.has(s)) limits.set(any, Math.min(limits.get(s), limits.get(any) ?? Infinity));
        else s.addEventListener("abort", () => fire(any, s.reason));
      }
      return any;
    }
  }
  class AbortController {
    signal = new AbortSignal();
    abort(reason = new DOMException("The signal has been aborted", "AbortError")) { fire(this.signal, reason); }
  }

  // --- timers ------------------------------------------------------------
  let lastTimer = 0;
  const timers = new Set();
  const start = (callback, ms, args, again) => {
    const id = ++lastTimer, wait = Math.min(Math.max(0, Number(ms) || 0), 2147483647);
    timers.add(id);
    (async () => {
      do {
        if (!(await native.sleep(id, Math.trunc(wait))) || !timers.has(id)) break;
        if (!again) timers.delete(id);
        try { typeof callback === "function" && callback(...args); } catch (e) { console.error(e); }
      } while (again && timers.has(id));
    })();
    return id;
  };
  const clear = (id) => { if (timers.delete(Number(id))) native.wake(Number(id)); };

  // --- addresses ---------------------------------------------------------
  const changed = Symbol("changed");
  const formDecode = (s) => {
    s = s.replace(/\+/g, " ");
    try { return decodeURIComponent(s); } catch { return fromUtf8(Uint8Array.from(unescape(s), (c) => c.charCodeAt(0))); }
  };
  const formEncode = (s) => encodeURIComponent(s.toWellFormed()).replace(/%20/g, "+").replace(/[!'()~]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase());
  class URLSearchParams {
    #list = [];
    constructor(init = "") {
      if (init && typeof init === "object") {
        if (typeof init[Symbol.iterator] === "function") for (const [k, v] of init) this.#list.push([String(k), String(v)]);
        else for (const k of Object.keys(init)) this.#list.push([k, String(init[k])]);
      } else this.#parse(String(init));
    }
    #parse(text) {
      this.#list = text.replace(/^\?/, "").split("&").filter(Boolean).map((part) => {
        const i = part.indexOf("=");
        return i < 0 ? [formDecode(part), ""] : [formDecode(part.slice(0, i)), formDecode(part.slice(i + 1))];
      });
    }
    #tell() { this[changed]?.(); }
    get size() { return this.#list.length; }
    append(k, v) { this.#list.push([String(k), String(v)]); this.#tell(); }
    delete(k, v) { this.#list = this.#list.filter((p) => p[0] !== String(k) || (v !== undefined && p[1] !== String(v))); this.#tell(); }
    get(k) { return this.#list.find((p) => p[0] === String(k))?.[1] ?? null; }
    getAll(k) { return this.#list.filter((p) => p[0] === String(k)).map((p) => p[1]); }
    has(k, v) { return this.#list.some((p) => p[0] === String(k) && (v === undefined || p[1] === String(v))); }
    set(k, v) {
      const i = this.#list.findIndex((p) => p[0] === String(k));
      if (i < 0) this.#list.push([String(k), String(v)]);
      else this.#list = this.#list.filter((p, j) => j <= i || p[0] !== String(k)).map((p, j) => (j === i ? [p[0], String(v)] : p));
      this.#tell();
    }
    sort() { this.#list.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0)); this.#tell(); }
    forEach(f, self) { for (const [k, v] of [...this.#list]) f.call(self, v, k, this); }
    *entries() { for (const p of this.#list) yield [...p]; }
    *keys() { for (const p of this.#list) yield p[0]; }
    *values() { for (const p of this.#list) yield p[1]; }
    [Symbol.iterator]() { return this.entries(); }
    toString() { return this.#list.map(([k, v]) => formEncode(k) + "=" + formEncode(v)).join("&"); }
    get [Symbol.toStringTag]() { return "URLSearchParams"; }
  }

  class URL {
    #parts; #params = null;
    constructor(url, base) {
      const found = native.url(String(url), base === undefined ? null : String(base));
      if (!found) throw new TypeError("Invalid URL: '" + url + "'");
      this.#parts = JSON.parse(found);
    }
    static canParse(url, base) { try { new URL(url, base); return true; } catch { return false; } }
    static parse(url, base) { try { return new URL(url, base); } catch { return null; } }
    static #write(p) {
      const user = p.username || p.password ? p.username + (p.password ? ":" + p.password : "") + "@" : "";
      const host = p.hostname || p.origin !== "null" ? "//" + user + p.hostname + (p.port ? ":" + p.port : "") : "";
      return p.protocol + host + p.pathname + p.search + p.hash;
    }
    #set(change, keepParams) {
      const found = native.url(URL.#write({ ...this.#parts, ...change }), null);
      if (found) this.#parts = JSON.parse(found);
      if (!keepParams) this.#params = null;
    }
    get href() { return URL.#write(this.#parts); }
    set href(v) { this.#parts = JSON.parse(native.url(String(v), null) ?? (() => { throw new TypeError("Invalid URL: '" + v + "'"); })()); this.#params = null; }
    get origin() { return this.#parts.origin; }
    get protocol() { return this.#parts.protocol; }
    set protocol(v) { this.#set({ protocol: String(v).replace(/:.*$/, "") + ":" }); }
    get username() { return this.#parts.username; }
    set username(v) { this.#set({ username: encodeURIComponent(v) }); }
    get password() { return this.#parts.password; }
    set password(v) { this.#set({ password: encodeURIComponent(v) }); }
    get host() { return this.#parts.hostname + (this.#parts.port ? ":" + this.#parts.port : ""); }
    set host(v) { const m = /^(\[[^\]]*\]|[^:]*)(?::(\d+))?/.exec(String(v)); this.#set({ hostname: m[1], port: m[2] ?? this.#parts.port }); }
    get hostname() { return this.#parts.hostname; }
    set hostname(v) { this.#set({ hostname: String(v) }); }
    get port() { return this.#parts.port; }
    set port(v) { this.#set({ port: String(v) }); }
    get pathname() { return this.#parts.pathname; }
    set pathname(v) { v = String(v).replace(/\?/g, "%3F").replace(/#/g, "%23"); this.#set({ pathname: v.startsWith("/") ? v : "/" + v }, true); }
    get search() { return this.#parts.search; }
    set search(v) { v = String(v).replace(/#/g, "%23"); this.#set({ search: v && !v.startsWith("?") ? "?" + v : v }); }
    get hash() { return this.#parts.hash; }
    set hash(v) { v = String(v); this.#set({ hash: v && !v.startsWith("#") ? "#" + v : v }, true); }
    get searchParams() {
      if (!this.#params) {
        const params = this.#params = new URLSearchParams(this.#parts.search);
        Object.defineProperty(params, changed, { value: () => { if (this.#params === params) { const s = params.toString(); this.#set({ search: s ? "?" + s : "" }, true); } } });
      }
      return this.#params;
    }
    toString() { return this.href; }
    toJSON() { return this.href; }
    get [Symbol.toStringTag]() { return "URL"; }
  }

  // --- fetch -------------------------------------------------------------
  class Headers {
    #list = [];
    constructor(init) {
      if (!init) return;
      if (typeof init[Symbol.iterator] === "function") for (const [k, v] of init) this.append(k, v);
      else for (const k of Object.keys(init)) this.append(k, init[k]);
    }
    append(k, v) { this.#list.push([Headers.#name(k), String(v).trim()]); }
    static #name(k) { k = String(k); if (!/^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/.test(k)) throw new TypeError("Invalid header name: " + k); return k.toLowerCase(); }
    delete(k) { k = String(k).toLowerCase(); this.#list = this.#list.filter((p) => p[0] !== k); }
    get(k) { k = String(k).toLowerCase(); const all = this.#list.filter((p) => p[0] === k); return all.length ? all.map((p) => p[1]).join(", ") : null; }
    getSetCookie() { return this.#list.filter((p) => p[0] === "set-cookie").map((p) => p[1]); }
    has(k) { k = String(k).toLowerCase(); return this.#list.some((p) => p[0] === k); }
    set(k, v) { this.delete(k); this.append(k, v); }
    *entries() {
      for (const k of [...new Set(this.#list.map((p) => p[0]))].sort()) {
        if (k === "set-cookie") for (const v of this.getSetCookie()) yield [k, v];
        else yield [k, this.get(k)];
      }
    }
    *keys() { for (const [k] of this.entries()) yield k; }
    *values() { for (const [, v] of this.entries()) yield v; }
    forEach(f, self) { for (const [k, v] of this.entries()) f.call(self, v, k, this); }
    [Symbol.iterator]() { return this.entries(); }
  }

  class Blob {
    #bytes;
    constructor(parts = [], options = {}) {
      const all = [...parts].map((p) => (p instanceof Blob ? p.#bytes : typeof p === "object" && p ? bytesOf(p) : utf8(p)));
      this.#bytes = new Uint8Array(all.reduce((n, b) => n + b.length, 0));
      let at = 0;
      for (const b of all) { this.#bytes.set(b, at); at += b.length; }
      this.type = String(options.type ?? "").toLowerCase();
    }
    get size() { return this.#bytes.length; }
    slice(a, b, type) { return new Blob([this.#bytes.slice(a, b)], { type }); }
    async arrayBuffer() { return this.#bytes.slice().buffer; }
    async bytes() { return this.#bytes.slice(); }
    async text() { return fromUtf8(this.#bytes); }
    static _bytes(blob) { return blob.#bytes; }
  }
  const blobBytes = Blob._bytes;
  delete Blob._bytes;
  class File extends Blob { constructor(parts, name, options) { super(parts, options); this.name = String(name); this.lastModified = options?.lastModified ?? Date.now(); } }

  class FormData {
    #list = [];
    append(k, v, name) { this.#list.push([String(k), v instanceof Blob ? (v instanceof File && name === undefined ? v : new File([v], name ?? "blob", { type: v.type })) : String(v)]); }
    delete(k) { this.#list = this.#list.filter((p) => p[0] !== k); }
    get(k) { return this.#list.find((p) => p[0] === k)?.[1] ?? null; }
    getAll(k) { return this.#list.filter((p) => p[0] === k).map((p) => p[1]); }
    has(k) { return this.#list.some((p) => p[0] === k); }
    set(k, v, name) { this.delete(k); this.append(k, v, name); }
    forEach(f, self) { for (const [k, v] of [...this.#list]) f.call(self, v, k, this); }
    *entries() { yield* this.#list; }
    *keys() { for (const p of this.#list) yield p[0]; }
    *values() { for (const p of this.#list) yield p[1]; }
    [Symbol.iterator]() { return this.entries(); }
  }

  /** [bytes or null, content type or null] of anything fetch takes as a body. */
  const bodyOf = (body) => {
    if (body === undefined || body === null) return [null, null];
    if (body instanceof URLSearchParams) return [utf8(body.toString()), "application/x-www-form-urlencoded;charset=UTF-8"];
    if (body instanceof Blob) return [blobBytes(body), body.type || null];
    if (body instanceof FormData) {
      const boundary = "----formdata" + Array.from(random(12), (b) => b.toString(16).padStart(2, "0")).join("");
      const quote = (s) => s.replace(/\r\n?|\n/g, "%0D%0A").replace(/"/g, "%22"), parts = [];
      for (const [k, v] of body) {
        parts.push("--" + boundary + '\r\nContent-Disposition: form-data; name="' + quote(k) + '"');
        if (v instanceof Blob) parts.push('; filename="' + quote(v.name) + '"\r\nContent-Type: ' + (v.type || "application/octet-stream") + "\r\n\r\n", v, "\r\n");
        else parts.push("\r\n\r\n" + v + "\r\n");
      }
      parts.push("--" + boundary + "--\r\n");
      return [blobBytes(new Blob(parts)), "multipart/form-data; boundary=" + boundary];
    }
    if (typeof body === "object" && (body instanceof ArrayBuffer || ArrayBuffer.isView(body))) return [bytesOf(body).slice(), null];
    return [utf8(body), "text/plain;charset=UTF-8"];
  };

  class Body {
    #read; #used = false;
    constructor(read) { this.#read = read; }
    get bodyUsed() { return this.#used; }
    async bytes() {
      if (this.#used) throw new TypeError("Body already consumed.");
      this.#used = true;
      return await this.#read();
    }
    async arrayBuffer() { const b = await this.bytes(); return b.byteLength === b.buffer.byteLength ? b.buffer : b.slice().buffer; }
    async text() { return fromUtf8(await this.bytes()); }
    async json() { return JSON.parse(await this.text()); }
    async blob() { return new Blob([await this.bytes()], { type: this.headers.get("content-type") ?? "" }); }
    /** The whole body as one piece: enough for code that reads it in a loop. */
    get body() {
      const self = this;
      let done = false;
      const read = async () => { if (done) return { done: true, value: undefined }; done = true; return { done: false, value: await self.bytes() }; };
      return { getReader: () => ({ read, cancel: async () => {}, releaseLock() {} }), cancel: async () => {}, async *[Symbol.asyncIterator]() { yield await self.bytes(); } };
    }
    static again(from) { const first = from.#read; let kept; from.#read = () => (kept ??= first()); return from.#read; }
  }

  class Request extends Body {
    constructor(input, init = {}) {
      const from = input instanceof Request ? input : null;
      const [bytes, type] = init.body !== undefined ? bodyOf(init.body) : [from?._bytes ?? null, null];
      super(async () => bytes ?? new Uint8Array(0));
      Object.defineProperty(this, "_bytes", { value: bytes });
      this.url = from ? from.url : new URL(input).href;
      this.method = String(init.method ?? from?.method ?? "GET");
      if (/^(get|head|post|put|delete|options)$/i.test(this.method)) this.method = this.method.toUpperCase();
      this.headers = new Headers(init.headers ?? from?.headers);
      this.redirect = init.redirect ?? from?.redirect ?? "follow";
      this.signal = init.signal ?? from?.signal ?? null;
      if (bytes && /^(GET|HEAD)$/.test(this.method)) throw new TypeError("Request with GET/HEAD method cannot have body.");
      if (type && !this.headers.has("content-type")) this.headers.set("content-type", type);
    }
    clone() { return new Request(this); }
  }

  class Response extends Body {
    constructor(body, init = {}, read) {
      const [bytes, type] = read ? [null, null] : bodyOf(body);
      super(read ?? (async () => bytes ?? new Uint8Array(0)));
      this.status = init.status ?? 200;
      this.statusText = init.statusText ?? "";
      this.headers = new Headers(init.headers);
      if (type && !this.headers.has("content-type")) this.headers.set("content-type", type);
      this.url = init.url ?? "";
      this.redirected = !!init.redirected;
      this.type = read ? "basic" : "default";
    }
    get ok() { return this.status >= 200 && this.status < 300; }
    clone() { if (this.bodyUsed) throw new TypeError("Body already consumed."); return new Response(null, this, Body.again(this)); }
    static json(data, init = {}) { const r = new Response(JSON.stringify(data), init); r.headers.set("content-type", "application/json"); return r; }
    static error() { return new Response(null, { status: 0 }); }
    static redirect(url, status = 302) { return new Response(null, { status, headers: { location: String(url) } }); }
  }

  let lastFetch = 0;
  const fetch = async (input, init = {}) => {
    const request = new Request(input, init), signal = request.signal, id = ++lastFetch;
    signal?.throwIfAborted?.();
    const end = signal ? limits.get(signal) : undefined;
    if (end !== undefined && end <= Date.now()) throw timedOut();
    const stop = () => native.abort(id);
    // A timeout signal's time goes along instead: see AbortSignal.timeout.
    const listens = signal && typeof signal.addEventListener === "function" && end === undefined;
    if (listens) signal.addEventListener("abort", stop);
    const failed = (e) => {
      if (signal?.aborted) return signal.reason;
      const message = String(e?.message ?? e);
      return message.includes("Signal timed out") ? timedOut() : new TypeError("error sending request for url (" + request.url + "): " + message);
    };
    let head;
    try {
      head = JSON.parse(await native.fetch(id, JSON.stringify({
        url: request.url, method: request.method, headers: [...request.headers], redirect: request.redirect,
        timeout: end === undefined ? 0 : Math.max(1, end - Date.now()) }), request._bytes ? toNative(request._bytes) : null));
    } catch (e) {
      if (listens) signal.removeEventListener("abort", stop);
      throw failed(e);
    }
    return new Response(null, head, async () => {
      try { return fromNative(await native.read(id)); } catch (e) { throw failed(e); } finally { if (listens) signal.removeEventListener("abort", stop); }
    });
  };

  // --- crypto ------------------------------------------------------------
  const random = (n) => fromNative(native.random(n));
  const hashName = (h) => String(typeof h === "string" ? h : h.name).toUpperCase();
  const algorithm = (a) => (typeof a === "string" ? { name: a } : a);
  const secrets = new WeakMap();
  class CryptoKey { constructor(bytes, type, algorithm, extractable, usages) { secrets.set(this, bytes); Object.assign(this, { type, algorithm, extractable, usages }); } }
  const run = (operation, name, key, data, extra, number, authenticated) => {
    try {
      return fromNative(native.crypto(operation, name, key ? toNative(key) : null, toNative(data), extra ? toNative(extra) : null, number ?? 0, authenticated ? toNative(authenticated) : null));
    } catch (e) { throw new DOMException(String(e?.message ?? e), "OperationError"); }
  };
  const cipher = (operation, a, key, data) => {
    const name = a.name.toUpperCase();
    data = bytesOf(data);
    return run(operation, name, secrets.get(key), data, a.iv ?? a.counter, a.tagLength ?? 128, a.additionalData).buffer;
  };
  const derive = (a, key, bits) => {
    if (a.name.toUpperCase() !== "PBKDF2") throw new DOMException(a.name + " is not supported", "NotSupportedError");
    const salt = bytesOf(a.salt), out = [];
    for (let block = 1; out.length * 8 < bits; block++) {
      const data = new Uint8Array(salt.length + 4);
      data.set(salt);
      new DataView(data.buffer).setUint32(salt.length, block);
      out.push(...run("pbkdf2", hashName(a.hash), secrets.get(key), data, null, a.iterations));
    }
    return Uint8Array.from(out.slice(0, bits / 8));
  };
  const unurl = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
  const crypto = {
    getRandomValues(array) { const view = bytesOf(array); for (let i = 0; i < view.length; i += 65536) view.set(random(Math.min(65536, view.length - i)), i); return array; },
    randomUUID() {
      const b = random(16);
      b[6] = b[6] & 15 | 64; b[8] = b[8] & 63 | 128;
      return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("").replace(/^(.{8})(.{4})(.{4})(.{4})/, "$1-$2-$3-$4-");
    },
    subtle: {
      async digest(a, data) { return run("digest", hashName(a), null, bytesOf(data)).buffer; },
      async importKey(format, data, a, extractable, usages) {
        if (format !== "raw" && !(format === "jwk" && data.kty === "oct")) throw new DOMException(format + " keys are not supported", "NotSupportedError");
        return new CryptoKey(format === "raw" ? bytesOf(data).slice() : unurl(data.k), "secret", algorithm(a), !!extractable, usages);
      },
      async generateKey(a, extractable, usages) { return new CryptoKey(random((a.length ?? 512) / 8), "secret", algorithm(a), !!extractable, usages); },
      async exportKey(format, key) { if (format !== "raw" || !key.extractable) throw new DOMException("Cannot export", "InvalidAccessError"); return secrets.get(key).slice().buffer; },
      async encrypt(a, key, data) { return cipher("encrypt", algorithm(a), key, data); },
      async decrypt(a, key, data) { return cipher("decrypt", algorithm(a), key, data); },
      async sign(a, key, data) { return run("hmac", hashName(key.algorithm.hash), secrets.get(key), bytesOf(data)).buffer; },
      async verify(a, key, signature, data) { const made = new Uint8Array(await this.sign(a, key, data)), given = bytesOf(signature); return made.length === given.length && made.every((b, i) => b === given[i]); },
      async deriveBits(a, key, bits) { return derive(a, key, bits).buffer; },
      async deriveKey(a, key, wanted, extractable, usages) { return new CryptoKey(derive(a, key, wanted.length ?? 256), "secret", algorithm(wanted), !!extractable, usages); },
    },
  };

  // --- WebAssembly -------------------------------------------------------
  const wasmError = (name) => { const E = class extends Error {}; Object.defineProperty(E, "name", { value: name }); Object.defineProperty(E.prototype, "name", { value: name }); return E; };
  const CompileError = wasmError("CompileError"), LinkError = wasmError("LinkError"), RuntimeError = wasmError("RuntimeError");
  const wasm = (Failed, operation, id, text = "", bytes = null) => {
    try { return native.wasm(operation, id, text, bytes ? toNative(bytes) : null); } catch (e) { throw new Failed(String(e?.message ?? e)); }
  };
  const moduleIds = new WeakMap();
  class Module { constructor(bytes) { moduleIds.set(this, wasm(CompileError, "compile", 0, "", bytesOf(bytes))); } }
  /** The module's memory lives in Kotlin. Once the page has asked for its buffer, the two are made equal around every call. */
  class Memory {
    #id; #buffer = null;
    constructor(id) { if (typeof id !== "number") throw new TypeError("WebAssembly.Memory is not supported"); this.#id = id; }
    get buffer() { if (!this.#buffer) this._take(true); return this.#buffer; }
    _give() { if (this.#buffer) wasm(RuntimeError, "write", this.#id, "", new Uint8Array(this.#buffer)); }
    _take(first) {
      if (!this.#buffer && !first) return;
      const now = fromNative(wasm(RuntimeError, "read", this.#id));
      if (this.#buffer && this.#buffer.byteLength === now.length) new Uint8Array(this.#buffer).set(now);
      else this.#buffer = now.slice().buffer;
    }
  }
  const wasmArgument = (type, v) => (type === "i32" ? String(Number(v) | 0) : type === "i64" ? String(BigInt.asIntN(64, BigInt(v))) : String(Number(v)));
  class Instance {
    constructor(module, imports) {
      const made = JSON.parse(wasm(LinkError, "instantiate", moduleIds.get(module))), memory = new Memory(made.id), exports = Object.create(null);
      for (const { name, kind, params } of made.exports) {
        if (kind === "memory") exports[name] = memory;
        else if (kind === "function") {
          exports[name] = (...args) => {
            const request = JSON.stringify([name, params.map((type, i) => wasmArgument(type, args[i]))]);
            memory._give();
            try {
              const results = JSON.parse(wasm(RuntimeError, "call", made.id, request)).map(([type, v]) => (type === "i64" ? BigInt(v) : Number(v)));
              return results.length > 1 ? results : results[0];
            } finally { memory._take(false); }
          };
        }
      }
      this.exports = Object.freeze(exports);
    }
  }
  define("WebAssembly", {
    Module, Instance, Memory, CompileError, LinkError, RuntimeError,
    validate(bytes) { try { new Module(bytes); return true; } catch { return false; } },
    async compile(bytes) { return new Module(bytes); },
    async instantiate(source, imports) {
      if (source instanceof Module) return new Instance(source, imports);
      const module = new Module(source);
      return { module, instance: new Instance(module, imports) };
    },
    async instantiateStreaming(response, imports) { return this.instantiate(await (await response).arrayBuffer(), imports); },
  });

  // --- console and the rest ----------------------------------------------
  const show = (v) => {
    if (typeof v === "string") return v;
    if (v instanceof Error) return (v.stack && !v.stack.startsWith(v.name) ? v.name + ": " + v.message + "\n" : "") + (v.stack || String(v));
    if (typeof v === "object" && v !== null) { try { return JSON.stringify(v) ?? String(v); } catch { return Object.prototype.toString.call(v); } }
    return String(v);
  };
  const print = (error) => (...args) => { native.print(error, args.map(show).join(" ")); };
  define("console", { log: print(false), info: print(false), debug: print(false), dir: print(false), table: print(false), warn: print(true), error: print(true), trace: print(true), assert: (ok, ...a) => { if (!ok) print(true)("Assertion failed", ...a); }, time() {}, timeEnd() {}, timeLog() {}, group() {}, groupEnd() {}, groupCollapsed() {}, count() {} });

  const began = Date.now();
  for (const [name, value] of Object.entries({
    TextEncoder, TextDecoder, btoa, atob, DOMException, Event, EventTarget, AbortSignal, AbortController, URLSearchParams, URL,
    Headers, Blob, File, FormData, Request, Response, fetch, crypto, CryptoKey,
    setTimeout: (f, ms, ...args) => start(f, ms, args, false), setInterval: (f, ms, ...args) => start(f, Math.max(1, ms), args, true),
    setImmediate: (f, ...args) => start(f, 0, args, false), clearTimeout: clear, clearInterval: clear, clearImmediate: clear,
    performance: { now: () => Date.now() - began, timeOrigin: began, mark() {}, measure() {} },
    navigator: { userAgent: "PopcornBox", language: "en-US", languages: ["en-US"], platform: "Linux" },
  })) define(name, value);
  if (typeof queueMicrotask !== "function") define("queueMicrotask", (f) => { Promise.resolve().then(f); });
  if (typeof structuredClone !== "function") define("structuredClone", (v) => clone(v, new Map()));
  const clone = (v, seen) => {
    if (typeof v === "function" || typeof v === "symbol") throw new DOMException(String(v) + " could not be cloned.", "DataCloneError");
    if (typeof v !== "object" || v === null) return v;
    if (seen.has(v)) return seen.get(v);
    if (v instanceof Date) return new Date(v);
    if (v instanceof RegExp) return new RegExp(v.source, v.flags);
    if (v instanceof ArrayBuffer) return v.slice(0);
    if (ArrayBuffer.isView(v)) return v.slice ? v.slice() : new DataView(v.buffer.slice(0), v.byteOffset, v.byteLength);
    const out = v instanceof Map ? new Map() : v instanceof Set ? new Set() : v instanceof Error ? new v.constructor(v.message) : Array.isArray(v) ? [] : {};
    seen.set(v, out);
    if (v instanceof Map) for (const [k, x] of v) out.set(clone(k, seen), clone(x, seen));
    else if (v instanceof Set) for (const x of v) out.add(clone(x, seen));
    else for (const k of Object.keys(v)) out[k] = clone(v[k], seen);
    return out;
  };

  // The runner reads its input as Node would give it.
  define("process", { stdin: {
    setEncoding() {},
    on(event, listener) { if (event === "data") Promise.resolve().then(() => listener(native.input())); else if (event === "end") Promise.resolve().then(() => Promise.resolve()).then(listener); },
  }, env: {}, argv: [] });
})();
