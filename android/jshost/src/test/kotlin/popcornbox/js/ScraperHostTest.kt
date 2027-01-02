package popcornbox.js

import com.google.gson.JsonParser
import com.sun.net.httpserver.HttpServer
import java.io.File
import java.net.InetAddress
import java.net.InetSocketAddress
import java.util.concurrent.Executors
import java.util.concurrent.TimeoutException
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertContains
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue

/** The app's real runner bundle with small scrapers, and a local site (which a scraper may not reach otherwise). */
class ScraperHostTest {
    private val bundle = File(System.getProperty("runner.bundle")).readText()
    private val open = ScraperHost(bundle) { false }
    private val host = ScraperHost(bundle)
    private val site = HttpServer.create(InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0).apply {
        executor = Executors.newCachedThreadPool { Thread(it).apply { isDaemon = true } }
        createContext("/") { x ->
            val body = x.requestBody.readBytes()
            val path = x.requestURI.toString()
            val (code, answer) = when {
                path.startsWith("/page") -> 200 to "<div class=a><a href='/x?q=é'>Näme</a></div>".toByteArray()
                path.startsWith("/echo") -> 200 to ("${x.requestMethod}|${x.requestHeaders.getFirst("Content-type")}|${x.requestHeaders.getFirst("User-agent")}|" +
                    "${x.requestHeaders.getFirst("Referer")}|${x.requestHeaders.getFirst("Authorization")}|").toByteArray() + body
                path.startsWith("/bytes") -> 200 to ByteArray(256) { it.toByte() }
                path.startsWith("/go") -> { x.responseHeaders.add("Location", "/echo"); 302 to ByteArray(0) }
                path.startsWith("/away") -> { x.responseHeaders.add("Location", "http://localhost:${x.localAddress.port}/echo"); 302 to ByteArray(0) }
                path.startsWith("/slow") -> { Thread.sleep(3000); 200 to ByteArray(0) }
                else -> 404 to "no".toByteArray()
            }
            x.responseHeaders.add("Set-Cookie", "a=1")
            x.responseHeaders.add("Set-Cookie", "b=2")
            runCatching { x.sendResponseHeaders(code, if (answer.isEmpty()) -1 else answer.size.toLong()); x.responseBody.write(answer) }
            x.close()
        }
        start()
    }
    private val base = "http://127.0.0.1:${site.address.port}"

    @AfterTest
    fun stop() = site.stop(0)

    private fun payload(code: String) = ScraperHost.gson.toJson(mapOf("action" to "getStreams", "code" to code, "tmdbId" to "10378",
        "mediaType" to "movie", "requestTimeoutMs" to 15000))

    /** What a scraper whose getStreams has [body] returns for each of its results: their "v". */
    private fun values(body: String, on: ScraperHost = open, hosts: List<String>? = null): List<String> {
        val r = on.run(payload("const BASE = '$base'; async function getStreams(id, type) { $body }; module.exports = { getStreams };"), hosts, 20_000)
        assertEquals(0, r.exitCode, r.stderr)
        val last = r.stdout.trim().lines().last()
        val list = JsonParser.parseString(last).asJsonArray.map { it.asJsonObject["v"].let { v -> if (v.isJsonPrimitive) v.asString else v.toString() } }
        assertTrue(list.isNotEmpty(), "nothing returned: ${r.stderr}")
        return list
    }

    private fun value(body: String, on: ScraperHost = open, hosts: List<String>? = null) = values(body, on, hosts).single()

    @Test
    fun `a scraper reads a page with cheerio and answers`() {
        assertEquals(listOf("10378 movie Näme /x?q=é"), values("""
            const ${'$'} = require('cheerio').load(await (await fetch(BASE + '/page')).text());
            return [{ v: id + ' ' + type + ' ' + ${'$'}('.a a').text() + ' ' + ${'$'}('a').attr('href') }];"""))
    }

    @Test
    fun `requests carry method, body and headers, and answers their bytes and cookies`() {
        val echo = values("""
            const post = (body, headers) => fetch(BASE + '/echo', { method: 'POST', body, headers: { Referer: 'https://r.example/', ...headers } }).then(r => r.text());
            const form = new FormData(); form.append('k', 'vé');
            return [{ v: await post(new URLSearchParams({ a: 'x y', b: '&' })) }, { v: await post(JSON.stringify({ n: 1 }), { 'Content-Type': 'application/json' }) },
                    { v: await post(form) }, { v: (await require('axios').post(BASE + '/echo', { z: 2 })).data }];""")
        assertTrue(echo[0].startsWith("POST|application/x-www-form-urlencoded;charset=UTF-8|Mozilla/"), echo[0])
        assertTrue(echo[0].endsWith("|https://r.example/|null|a=x+y&b=%26"), echo[0])
        assertTrue(echo[1].startsWith("POST|application/json|") && echo[1].endsWith("{\"n\":1}"), echo[1])
        assertTrue(echo[2].startsWith("POST|multipart/form-data; boundary=") && "name=\"k\"\r\n\r\nvé\r\n" in echo[2], echo[2])
        assertTrue(echo[3].endsWith("{\"z\":2}"), echo[3])
        assertEquals("256 255 a=1;b=2 404 false", value("""
            const r = await fetch(BASE + '/bytes'), b = new Uint8Array(await r.arrayBuffer()), none = await fetch(BASE + '/none');
            return [{ v: [b.length, b[255], r.headers.getSetCookie().join(';'), none.status, none.ok].join(' ') }];"""))
    }

    @Test
    fun `redirects are followed or shown, and secrets stay with their host`() {
        val r = values("""
            const a = await fetch(BASE + '/go', { method: 'POST', body: 'x', headers: { Authorization: 'secret' } }), t = await a.text();
            const b = await fetch(BASE + '/go', { redirect: 'manual' });
            const c = await (await fetch(BASE + '/away', { headers: { Authorization: 'secret' } })).text();
            return [{ v: a.redirected + ' ' + a.url.endsWith('/echo') + ' ' + t }, { v: b.status + ' ' + b.headers.get('location') }, { v: c }];""")
        assertTrue(r[0].startsWith("true true GET|null|") && r[0].endsWith("|secret|"), r[0])
        assertEquals("302 /echo", r[1])
        assertTrue(r[2].endsWith("|null|null|"), r[2])
    }

    @Test
    fun `this device and hosts that are not allowed are out of reach`() {
        val tries = "return Promise.all([BASE, 'http://localhost:${site.address.port}', 'http://[::1]:1', 'http://0.0.0.0:1', 'http://2130706433:${site.address.port}', " +
            "'http://127.1:${site.address.port}', 'http://[::ffff:127.0.0.1]:${site.address.port}']" +
            ".map(u => fetch(u + '/echo').then(r => ({ v: 'reached ' + u }), e => ({ v: 'refused' }))));"
        assertEquals(setOf("refused"), values(tries, host).toSet())
        // Also after a redirect.
        assertEquals("refused", value("return [await fetch(BASE + '/away').then(() => ({ v: 'reached' }), () => ({ v: 'refused' }))];", open, listOf("127.0.0.1")))
        assertEquals("200", value("return [{ v: String((await fetch(BASE + '/echo')).status) }];", open, listOf("127.0.0.1")))
    }

    @Test
    fun `nothing of the host is left for a scraper`() {
        assertEquals("[]", value("return [{ v: Object.getOwnPropertyNames(globalThis).filter(n => /^__(input|print|sleep|wake|url|fetch|read|abort|decode|encode|random|crypto|wasm)$/.test(n)) }];"))
        assertEquals("undefined undefined undefined", value("return [{ v: [typeof Deno, typeof Java, typeof std].join(' ') }];"))
    }

    @Test
    fun `timeouts and aborts end a request`() {
        val start = System.nanoTime()
        assertEquals(listOf("TimeoutError", "AbortError", "true"), values("""
            const c = new AbortController(); setTimeout(() => c.abort(), 200);
            const name = (p) => p.then(() => 'answered', e => e.name);
            return [{ v: await name(fetch(BASE + '/slow', { signal: AbortSignal.timeout(300) })) }, { v: await name(fetch(BASE + '/slow', { signal: c.signal })) },
                    { v: String(AbortSignal.abort().aborted) }];"""))
        assertTrue((System.nanoTime() - start) / 1e9 < 2.5, "waited for the slow answer")
    }

    @Test
    fun `a run ends with its result, not with timers that were cleared`() {
        val start = System.nanoTime()
        assertEquals("1 2", value("""
            const seen = []; const late = setTimeout(() => {}, 15000); let n = 0;
            await new Promise(done => { const t = setInterval(() => { seen.push(++n); if (n === 2) { clearInterval(t); done(); } }, 5); });
            clearTimeout(late); await fetch(BASE + '/echo');
            return [{ v: seen.join(' ') }];"""))
        assertTrue((System.nanoTime() - start) / 1e9 < 8, "waited for a cleared timer")
    }

    @Test
    fun `a scraper that never ends is stopped`() {
        for (body in listOf("while (true) {}", "await new Promise(r => setTimeout(r, 60000));", "await fetch(BASE + '/slow');")) {
            val start = System.nanoTime()
            assertFailsWith<TimeoutException>(body) { open.run(payload("const BASE = '$base'; module.exports = { getStreams: async () => { $body } };"), null, 800) }
            assertTrue((System.nanoTime() - start) / 1e9 < 2.5, "$body went on")
        }
    }

    @Test
    fun `broken code is an empty answer with the reason`() {
        val r = open.run(payload("this is not javascript"), null, 10_000)
        assertEquals("[]", r.stdout.trim())
        assertContains(r.stderr, "Error evaluating scraper code")
        assertContains(open.run(payload("module.exports = { getStreams: async () => { throw new Error('site is down'); } }"), null, 10_000).stderr, "site is down")
    }

    @Test
    fun `addresses behave as on the web`() {
        assertEquals(listOf(
            "https://a.example/d?x=1#h", "a.example:8080 8080 /b%20c ?q=1&q=2 #z https://a.example:8080", "1,2", "https://a.example/?a=b+c&d=%26%C3%A9",
            "https://a.example/new?z=1", "magnet: ?xt=urn:btih:abc urn:btih:abc", "TypeError", "//cdn.example/v.mp4 → https://cdn.example/v.mp4"), values("""
            const u = new URL('https://a.example:8080/b c?q=1&q=2#z'), s = new URL('https://a.example/'), p = new URL('https://a.example/old?y=1'), m = new URL('magnet:?xt=urn:btih:abc');
            s.searchParams.set('a', 'b c'); s.searchParams.append('d', '&é'); p.search = 'z=1'; p.pathname = 'new';
            let bad; try { new URL('/x'); } catch (e) { bad = e.name; }
            return [new URL('../d?x=1#h', 'https://a.example/b/c').href, [u.host, u.port, u.pathname, u.search, u.hash, u.origin].join(' '), u.searchParams.getAll('q').join(),
                    String(s), p.href, [m.protocol, m.search, m.searchParams.get('xt')].join(' '), bad,
                    '//cdn.example/v.mp4 → ' + new URL('//cdn.example/v.mp4', 'https://a.example/x').href].map(v => ({ v }));"""))
    }

    @Test
    fun `text, base64 and encryption`() {
        assertEquals(listOf(
            "aMOp/w== héÿ", "é|é|€", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            "f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8", "120fb6cffcf8b32c43e7225256c4f837a86548c92ccc35480805987cb70be17b",
            "AES-GCM:hello", "AES-CBC:hello", "AES-CTR:hello", "5f4dcc3b5aa765d61d8327deb882cf99", "true"), values("""
            const hex = b => Buffer.from(new Uint8Array(b)).toString('hex'), e = new TextEncoder(), out = [];
            out.push(btoa('h\u00c3\u00a9\u00ff') + ' ' + new TextDecoder('latin1').decode(Uint8Array.from([104, 233, 255])));
            const d = new TextDecoder(); out.push(atob('w6k=').length === 2 && new TextDecoder().decode(Uint8Array.from(atob('w6k='), c => c.charCodeAt(0))) + '|'
                + d.decode(Uint8Array.of(0xc3), { stream: true }) + d.decode(Uint8Array.of(0xa9)) + '|' + new TextDecoder('windows-1252').decode(Uint8Array.of(0x80)));
            out.push(hex(await crypto.subtle.digest('SHA-256', e.encode('abc'))));
            const mac = await crypto.subtle.importKey('raw', e.encode('key'), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
            out.push(hex(await crypto.subtle.sign('HMAC', mac, e.encode('The quick brown fox jumps over the lazy dog'))));
            const pass = await crypto.subtle.importKey('raw', e.encode('password'), 'PBKDF2', false, ['deriveBits']);
            out.push(hex(await crypto.subtle.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt: e.encode('salt'), iterations: 1 }, pass, 256)));
            for (const [name, a] of [['AES-GCM', { iv: new Uint8Array(12) }], ['AES-CBC', { iv: new Uint8Array(16) }], ['AES-CTR', { counter: new Uint8Array(16), length: 64 }]]) {
                const k = await crypto.subtle.importKey('raw', new Uint8Array(32), name, false, ['encrypt', 'decrypt']);
                out.push(name + ':' + new TextDecoder().decode(await crypto.subtle.decrypt({ name, ...a }, k, await crypto.subtle.encrypt({ name, ...a }, k, e.encode('hello')))));
            }
            out.push(require('crypto-js').MD5('password').toString());
            out.push(String(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(crypto.randomUUID()) && structuredClone({ a: [1] }).a[0] === 1));
            return out.map(v => ({ v }));"""))
    }

    /** (module (memory (export "memory") 1) a function per export): add(i32,i32), twice(i64), inc(ptr) adds 1 to a byte, half(f64), grow(), spin(). */
    private val wasm = "new Uint8Array([0,97,115,109,1,0,0,0, 1,28,6, 96,2,127,127,1,127, 96,1,126,1,126, 96,1,127,0, 96,1,124,1,124, 96,0,1,127, 96,0,0, " +
        "3,7,6,0,1,2,3,4,5, 5,3,1,0,1, 7,51,7, 6,109,101,109,111,114,121,2,0, 3,97,100,100,0,0, 5,116,119,105,99,101,0,1, 3,105,110,99,0,2, 4,104,97,108,102,0,3, 4,103,114,111,119,0,4, 4,115,112,105,110,0,5, " +
        "10,63,6, 7,0,32,0,32,1,106,11, 7,0,32,0,32,0,124,11, 15,0,32,0,32,0,45,0,0,65,1,106,58,0,0,11, 14,0,32,0,68,0,0,0,0,0,0,224,63,162,11, 6,0,65,1,64,0,11, 7,0,3,64,12,0,11,11])"

    @Test
    fun `WebAssembly computes and shares its memory`() {
        assertEquals(listOf("-2", "-18014398509481984", "1.75", "5", "1 131072 5", "CompileError false true"), values("""
            const { instance, module } = await WebAssembly.instantiate($wasm, {}), e = instance.exports, out = [];
            out.push(e.add(2147483647, 2147483647), e.twice(-9007199254740992n), e.half(3.5));
            const view = new Uint8Array(e.memory.buffer, 100, 1); view[0] = 4; e.inc(100); out.push(view[0]);
            out.push([e.grow(), e.memory.buffer.byteLength, new Uint8Array(e.memory.buffer)[100]].join(' '));
            let bad; try { await WebAssembly.compile(new Uint8Array(8)); } catch (x) { bad = x.name; }
            out.push([bad, WebAssembly.validate(new Uint8Array(3)), (await WebAssembly.instantiate(module)).exports.add(1, 1) === 2].join(' '));
            return out.map(v => ({ v: String(v) }));"""))
        val start = System.nanoTime()
        assertFailsWith<TimeoutException> { open.run(payload("module.exports = { getStreams: async () => (await WebAssembly.instantiate($wasm)).instance.exports.spin() };"), null, 800) }
        assertTrue((System.nanoTime() - start) / 1e9 < 3, "the module went on")
    }

    @Test
    fun `encryption with authenticated data`() {
        assertEquals(listOf("hello", "OperationError"), values("""
            const k = await crypto.subtle.importKey('raw', new Uint8Array(32), 'AES-GCM', false, ['encrypt', 'decrypt']), e = new TextEncoder(), iv = new Uint8Array(12);
            const secret = await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: e.encode('a') }, k, e.encode('hello'));
            const read = (ad) => crypto.subtle.decrypt({ name: 'AES-GCM', iv, additionalData: e.encode(ad) }, k, secret).then(b => new TextDecoder().decode(b), x => x.name);
            return [{ v: await read('a') }, { v: await read('b') }];"""))
    }

    @Test
    fun `scrapers run side by side`() {
        val pool = Executors.newFixedThreadPool(4)
        val answers = (1..8).map { n -> pool.submit<String> { value("const t = await (await fetch(BASE + '/echo?$n')).text(); return [{ v: '$n' + t.slice(0, 3) }];") } }.map { it.get() }
        pool.shutdown()
        assertEquals((1..8).map { "${it}GET" }, answers)
    }
}
