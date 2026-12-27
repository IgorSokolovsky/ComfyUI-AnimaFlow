// The Finish panel: joining, music, subtitles, upscale and the finished files.
import { blockedText } from "./blocked.mjs";
import { button, dialog, el, field, select as choose } from "./dom.mjs";
import { clock, finishOf, timeline } from "./film.mjs";
import { hushers } from "./host.mjs";
import { J, queueUpscale, startJoin, stopJoin } from "./join.mjs";
import { M, keyOf, stateOf } from "./make.mjs";
import { progressBlock } from "./makeview.mjs";
import { U, chooseTrack, trackPlayer, uploadTrack } from "./music.mjs";
import { comfy } from "./runner.mjs";
import { section } from "./sections.mjs";
import { segments } from "./shots.mjs";
import { S, draw, edit, select } from "./store.mjs";
import { T, approvedTake } from "./takes.mjs";

const SUBTITLES = [["off", "Off"], ["in", "Burned in"], ["file", "Separate file"], ["both", "Both"]];

export function counts(film, episode = "", list = T.list) {
  const all = timeline(film).filter(({ scene }) => !episode || scene.episode === episode);
  const left = all.filter(({ clip }) => !approvedTake(clip, list));
  return { total: all.length, approved: all.length - left.length, first: left[0]?.clip.id || null };
}

export function leftOutText({ total, approved }) {
  const left = total - approved;
  if (!approved) return "No clip is approved yet.";
  if (!left) return "All " + total + " clips are approved.";
  return approved + " of " + total + " clips are approved. The other " + (left === 1 ? "1 is" : left + " are") + " left out.";
}

const fileUrl = (file, name = file.name) => comfy.api.apiURL("/view?" + new URLSearchParams({ filename: name, subfolder: file.subfolder, type: "output" }));
export const srtName = (file) => typeof file.srt === "string" ? file.srt : file.srt ? file.name.replace(/\.mp4$/i, ".srt") : "";

const set = (name, value, options) => edit((film) => { film.finish = { ...finishOf(film), [name]: value }; }, options);
const choice = (label, options, name) => segments(label, options, finishOf(S.film)[name], (value) => set(name, value));

function volume(label, name) {
  const value = finishOf(S.film)[name];
  const shown = el("span", { textContent: value + "%" });
  const range = el("input", { type: "range", min: 0, max: 100, step: 5, value });
  range.addEventListener("input", () => {
    set(name, Number(range.value), { except: ["right"], together: name });
    shown.textContent = range.value + "%";
  });
  return el("label", {}, el("span", { className: "row apart" }, label, shown), range);
}

function music() {
  const { track } = finishOf(S.film);
  const pick = button(track ? "Choose another" : "Choose from ComfyUI", () => chooseTrack(pick), "", { disabled: U.busy });
  return [
    track ? el("p", { className: "small", textContent: track }) : el("p", { className: "soft small", textContent: "Without a track, the clips keep the music they were made with." }),
    track && !S.readOnly ? trackPlayer(track) : null,
    el("div", { className: "row" }, pick, button(U.busy ? "Uploading…" : "Upload", uploadTrack, "", { disabled: U.busy }),
      track ? button("Remove", () => set("track", ""), "bare") : null),
    U.error ? el("p", { className: "look small", attrs: { role: "alert" }, textContent: U.error }) : null,
    track ? [volume("Music volume", "volume"), volume("Clips' own sound", "clip_volume"), choice("Quieter during speech", [[true, "On"], [false, "Off"]], "quieter"),
      el("p", { className: "soft small", textContent: "Clips already made keep their own music until you make them again." })] : null];
}

function joinSettings() {
  const episodes = S.film.episodes;
  return [choice("Between scenes", [["cut", "Hard cut"], ["fade", "Short fade"]], "fade"),
    episodes.length > 1 ? field("What to join", choose([["", "The whole film"], ...episodes.map((episode, at) => [episode.id, "Episode " + (at + 1) + ": " + episode.title])], J.episode, (value) => { J.episode = value; draw(); })) : null,
    el("p", { className: "soft small", textContent: "Only the approved takes are used." })];
}

function progress() {
  if (!J.state) return null;
  return el("div", { className: "making", attrs: { role: "status" } }, el("span", { attrs: { "data-join-text": "" }, textContent: J.text }),
    el("span", { className: "bar-track", attrs: { "data-join-bar": "" } }, el("i", { style: { width: Math.round(100 * (J.done || 0)) + "%" } })),
    el("div", { className: "row" }, button("Stop", stopJoin)));
}

function play(file) {
  const video = el("video", { controls: true, autoplay: true, playsInline: true, src: fileUrl(file), className: "finished" });
  const stop = () => video.pause();
  hushers.add(stop);
  const box = dialog(file.name, video);
  box.classList.add("wide");
  box.addEventListener("close", () => { stop(); hushers.delete(stop); });
}

const link = (label, href, name) => el("a", { className: "btn bare", href, download: name, textContent: label });
const size = (bytes) => bytes >= 1024 * 1024 ? (bytes / 1024 / 1024).toFixed(1) + " MB" : Math.round(bytes / 1024) + " KB";

function fileRow(file) {
  const key = keyOf({ film: S.id, kind: "upscale", id: file.name });
  const job = stateOf(key);
  const srt = srtName(file);
  const failed = !job && M.failed.get(key);
  return el("li", {}, el("b", { textContent: file.name }),
    el("span", { className: "soft small", textContent: [clock(file.seconds), file.width + "x" + file.height, size(file.size), file.upscaled ? "upscaled" : ""].filter(Boolean).join(", ") }),
    el("div", { className: "row" }, button("Play", () => play(file)), link("Download", fileUrl(file), file.name),
      srt ? link("Download subtitles", fileUrl(file, srt), srt) : null,
      file.upscaled || S.readOnly || job ? null : button("Upscale 2x", () => queueUpscale(file), "bare")),
    job ? progressBlock(key, job) : null,
    failed ? el("p", { className: "look small", attrs: { role: "alert" }, textContent: "Not upscaled: " + failed.reason }) : null);
}

export function finishPanel() {
  const count = counts(S.film, J.episode);
  const all = counts(S.film);
  const finish = finishOf(S.film);
  // Filled only when joining is the next step, so there is one filled button on screen.
  const ready = all.total > 0 && all.approved === all.total;
  return [
    el("div", { className: "heading" }, el("h2", { textContent: "Finish the film" }),
      el("p", { className: "soft small", textContent: T.loaded ? leftOutText(count) : "Looking at the takes…" }),
      T.loaded && count.first ? button("Show the first one", () => select(count.first), "bare") : null),
    el("fieldset", { disabled: S.readOnly },
      section("join", "Join", S.film.episodes.length > 1 ? S.film.episodes.length + " episodes" : finish.fade === "fade" ? "Short fade" : "Hard cut", joinSettings()),
      section("music", "Music", finish.track || "The clips' own", music()),
      section("subtitles", "Subtitles", SUBTITLES.find(([id]) => id === finish.subtitles)?.[1] || "Off",
        choice("Subtitles", SUBTITLES, "subtitles"), el("p", { className: "soft small", textContent: "From the dialogue, timed by the shots." })),
      section("upscale", "Upscale", finish.upscale ? "2x" : "Off", choice("After joining", [[false, "Off"], [true, "Upscale 2x"]], "upscale"),
        el("p", { className: "soft small", textContent: "The normal version is kept." }))),
    S.readOnly ? null : el("div", { className: "row" }, button("Join the film", startJoin, ready ? "go" : "", { disabled: Boolean(J.state) || !count.approved })),
    progress(),
    J.blocked ? blockedText(J.blocked) : null,
    J.error ? el("p", { className: "look small", attrs: { role: "alert" }, textContent: J.error }) : null,
    !J.state && J.text ? el("p", { className: "fine small", textContent: J.text }) : null,
    J.notes.map((note) => el("p", { className: "soft small", textContent: note })),
    J.filesError ? el("p", { className: "look small", textContent: J.filesError }) : null,
    J.files.length ? el("ul", { className: "finished-files" }, J.files.map(fileRow)) : null,
  ];
}
