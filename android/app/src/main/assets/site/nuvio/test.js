// Checks what real scrapers need: a secure request, HTML, encryption, and that this device is out of reach.
async function getStreams(tmdbId, mediaType, season, episode) {
  const cheerio = require("cheerio"), CryptoJS = require("crypto-js");
  const film = await (await fetch(`https://api.themoviedb.org/3/movie/${tmdbId}?api_key=${TMDB_API_KEY}`)).json();
  const imdb = cheerio.load(`<p><b>${film.imdb_id}</b></p>`)("p b").text();
  const own = await fetch("http://127.0.0.1:1/").then(() => "reached", (e) => (String(e.message).includes("Not allowed") ? "refused" : "tried"));
  const secret = CryptoJS.AES.decrypt(CryptoJS.AES.encrypt("ok", "key").toString(), "key").toString(CryptoJS.enc.Utf8);
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode("abc")))[0];
  return [{ name: "Test 720p", title: `Big Buck Bunny 2008 720p | found ${imdb} | own device ${own} | ${secret} ${digest}`, url: "https://cdn.example/nuvio.mp4", quality: "720p" }];
}
module.exports = { getStreams };
