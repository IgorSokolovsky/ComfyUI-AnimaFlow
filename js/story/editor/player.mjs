// The player. A clip is a sketch: a card with its text, shown for the clip's length.
import { $, el, icon, iconButton, image, show } from "./dom.mjs";
import { CAMERAS, FRAMINGS, byId, clipAt, clock, hue, pictureUrl, shotAt, total, voiceColour } from "./film.mjs";
import { S, clips, draw, filmUrl, onDraw, select, selected } from "./store.mjs";
import { follow } from "./timeline.mjs";
import { markLine } from "./script.mjs";

const nameIn = (options, id) => options.find(([key]) => key === id)[1];
let shown = "";
let last = 0;

function card(entry, { index: cut, shot }) {
  const { scene, clip, number, index } = entry;
  const place = byId(S.film.places, scene.place);
  const people = clip.who.map((id) => byId(S.film.characters, id)).filter(Boolean);
  const setting = [place ? place.name : "", scene.light === "night" ? "night" : "day", scene.mood].filter(Boolean).join(", ");
  const seen = people.filter((person) => person.picture);
  return el("div", { className: "card " + scene.light + (place && place.picture ? " pictured" : ""), style: { "--hue": hue(S.film, scene) } },
    place && place.picture ? image(pictureUrl(filmUrl(), place.picture, false), "", "backdrop") : null,
    el("div", { className: "card-top" }, el("span", { textContent: "Scene " + number + ", clip " + (index + 1) + ((clip.cuts || []).length ? ", shot " + (cut + 1) : "") }), el("span", { textContent: setting })),
    el("p", { className: "card-what", textContent: shot.what || "Nothing described yet" }),
    el("div", { className: "card-people" }, seen.map((person) => el("figure", {}, image(pictureUrl(filmUrl(), person.picture)), el("figcaption", { className: "person-dot", style: { "--who": voiceColour(S.film, person.id) }, textContent: person.name }))),
      people.filter((person) => !person.picture).map((person) =>
        el("span", { className: "person-dot", style: { "--who": voiceColour(S.film, person.id) }, textContent: person.name }))),
    el("div", { className: "card-camera", textContent: nameIn(FRAMINGS, shot.framing) + " shot, camera " + nameIn(CAMERAS, shot.camera).toLowerCase() }));
}

function message(title, text) {
  return el("div", { className: "card day" }, el("p", { className: "card-what", textContent: title }), el("p", { className: "soft", textContent: text }));
}

function portrait(row) {
  return el("div", { className: "portrait" }, image(pictureUrl(filmUrl(), row.picture, false), row.name));
}

function frame() {
  if (!S.film) return;
  const all = clips();
  const entry = clipAt(all, S.time);
  const now = entry && shotAt(entry, S.time);
  let key = "none" + S.film.episodes.length + (S.work ? S.work.text : "");
  let content;
  if (S.item) {
    const row = byId(S.film[S.item.kind], S.item.id);
    key = JSON.stringify([row.id, row.name, row.look, row.picture]);
    content = () => row.picture ? portrait(row) : message(row.name || "No name yet", row.look || "No description yet");
  } else if (entry) {
    key = JSON.stringify([entry.scene, entry.clip, entry.number, entry.index, now.index, [...S.film.characters, ...S.film.places].map((row) => [row.id, row.name, row.picture])]);
    content = () => card(entry, now);
  } else {
    content = () => message(S.work ? S.work.text : "Nothing to play yet", S.work ? "Your film appears here part by part." : "Let the writer continue.");
  }
  if (key !== shown) {
    shown = key;
    $("screen").replaceChildren(content());
  }
  const line = entry && !S.item && now.shot.line;
  const progress = entry ? (S.time - entry.at - now.at) / now.seconds : 0;
  const speaker = line && byId(S.film.characters, line.who);
  const speaking = Boolean(line && line.text.trim()) && (!S.playing || (progress > 0.08 && progress < 0.94));
  const caption = speaking ? (speaker ? speaker.name + ": " : "") + line.text : "";
  if ($("caption").textContent !== caption) $("caption").textContent = caption;
  const time = clock(S.time);
  if ($("now").textContent !== time) $("now").textContent = time;
  $("scrub").value = S.time;
}

export function setPlaying(on) {
  const all = clips();
  if (on && !all.length) return;
  S.playing = on;
  if (on) {
    S.item = null;
    if (S.time >= total(all) - 0.2) S.time = 0;
    last = performance.now();
    requestAnimationFrame(tick);
  } else {
    const entry = clipAt(all, S.time);
    S.clip = entry ? entry.clip.id : null;
  }
  draw();
}

function tick(now) {
  if (!S.playing || !S.film) return;
  // After a background tab the clock may jump; never skip more than a moment.
  S.time += Math.min(0.25, Math.max(0, (now - last) / 1000));
  last = now;
  const length = total(clips());
  if (S.time >= length) {
    S.time = Math.max(0, length - 0.01);
    setPlaying(false);
    return;
  }
  moved();
  requestAnimationFrame(tick);
}

export function moved() {
  frame();
  follow();
  markLine();
}

export function seek(time) {
  S.time = Math.min(Math.max(0, time), Math.max(0, total(clips()) - 0.01));
  S.item = null;
  moved();
}

export function landed() { // the end of a seek: the details follow the clip under the playhead
  const entry = clipAt(clips(), S.time);
  if (entry) select(entry.clip.id, { keepTime: true });
}

export function step(by) {
  const all = clips();
  const current = S.playing ? clipAt(all, S.time) : selected();
  const next = all[all.findIndex((entry) => entry.clip.id === (current && current.clip.id)) + by];
  if (next) select(next.clip.id);
}

function paint() {
  const film = Boolean(S.film);
  const ready = film && S.film.episodes.length > 0;
  show($("screen"), ready);
  show($("transport"), ready);
  show($("caption"), ready);
  if (!ready) {
    shown = "";
    return;
  }
  const length = total(clips());
  $("play").replaceChildren(icon(S.playing ? "pause" : "play"));
  $("play").setAttribute("aria-label", S.playing ? "Pause" : "Play");
  for (const control of $("transport").querySelectorAll("button, input")) control.disabled = !length;
  $("scrub").max = length;
  $("length").textContent = " / " + clock(length);
  frame();
}

export function initPlayer() {
  $("keys").prepend(iconButton("previous", "Previous clip", () => step(-1)));
  $("keys").append(iconButton("next", "Next clip", () => step(1)));
  $("play").addEventListener("click", () => setPlaying(!S.playing));
  $("scrub").addEventListener("input", () => seek(Number($("scrub").value)));
  $("scrub").addEventListener("change", () => { if (!S.playing) landed(); });
  onDraw("player", paint);
}
