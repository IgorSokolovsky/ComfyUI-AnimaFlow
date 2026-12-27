// Questions about a film. Nothing here touches the page or the network.
export const TYPES = [["short_drama", "short drama"], ["music_video", "music video"], ["anime", "anime"]];
export const SHAPES = [["wide", "wide picture"], ["phone", "phone picture"], ["square", "square picture"]];
export const LENGTHS = [1, 2, 4, 6, 10, 20, 30, 60, 90, 120];
export const FRAMINGS = [["wide", "Wide"], ["medium", "Medium"], ["close", "Close"]];
export const CAMERAS = [["still", "Still"], ["push_in", "Push in"], ["pull_back", "Pull back"], ["pan", "Pan"], ["follow", "Follow"]];
export const LIGHTS = [["day", "Day"], ["night", "Night"]];
export const WORDS_PER_SECOND = 2.5;
const VOICES = ["#8db8f2", "#f3c94f", "#86cf9f", "#e79ab8", "#d0ac86", "#b9a6ee", "#7fd3d8", "#ff9f7c"];
const HUES = [205, 28, 262, 150, 340, 48, 185, 95];

export const lengthName = (minutes) => minutes === 60 ? "1 hour" : minutes > 60 ? minutes / 60 + " hours" : minutes === 1 ? "1 minute" : minutes + " minutes";
export const clock = (seconds) => Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0");
export const words = (text) => (text.match(/\S+/g) || []).length;
export const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(4)), (b) => b.toString(16).padStart(2, "0")).join("");
export const byId = (rows, id) => rows.find((row) => row.id === id) || null;

export function isAdult(age) {
  return /^\s*\d{1,3}\s*$/.test(age) && Number(age) >= 18 && Number(age) <= 120;
}

export function voiceColour(film, id) {
  const index = film.characters.findIndex((person) => person.id === id);
  return index < 0 ? "#c3ced6" : VOICES[index % VOICES.length];
}

export function hue(film, scene) {
  const index = film.places.findIndex((place) => place.id === scene.place);
  return index < 0 ? 210 : HUES[index % HUES.length];
}

export const promptOf = (row, want) => (row.prompts || {})[want] || { text: "", basis: "" };

export function setPrompt(row, want, text, made) {
  row.prompts = { ...row.prompts, [want]: { text, basis: made } };
}

// The picture an edit or a sheet starts from.
export const reference = (row, want) => want === "sheet" ? row.picture : want === "fit" || want === "face" ? (origin(row) || {}).id || "" : "";

// Which workflow makes this kind of picture.
export const jobFor = (want) => want === "sheet" ? "sheet" : want === "main" ? "picture" : "edit";

// A new version becomes the one in use.
export function addVersion(row, version) {
  row.pictures = [...(row.pictures || []), version];
  if (version.kind === "sheet") row.sheet = version.id;
  else usePicture(row, version.id);
}

export const FINISH = { track: "", volume: 50, clip_volume: 100, quieter: true, fade: "cut", subtitles: "off", upscale: false };
export const finishOf = (film) => ({ ...FINISH, ...film.finish });

// Every clip in order, with its scene and start time: {scene, clip, number, index, at}.
export function timeline(film) {
  let at = 0;
  return film.scenes.flatMap((scene, s) => scene.clips.map((clip, index) => {
    const entry = { scene, clip, number: s + 1, index, at };
    at += clip.seconds;
    return entry;
  }));
}

// Every shot of a clip: {index, shot, at, seconds}. shot is the clip itself, or the cut that starts it.
export function shots(clip) {
  const cuts = clip.cuts || [];
  return [clip, ...cuts].map((shot, index) => {
    const at = index ? shot.at : 0;
    return { index, shot, at, seconds: (cuts[index] ? cuts[index].at : clip.seconds) - at };
  });
}

export const shotAt = (entry, time) => shots(entry.clip).findLast((shot) => time >= entry.at + shot.at - 0.001) || shots(entry.clip)[0];
export const restingTime = (entry) => entry.at + shots(entry.clip)[0].seconds * 0.3; // where a selected clip is shown

export const newClip = () => ({ id: newId(), what: "", line: null, framing: "medium", camera: "still", who: [], objects: [], seconds: 6, cuts: [], continues: false, end: "", approved: "", prompt: { text: "", format: "six_section", basis: "", refs: [] } });

// A new length. The cuts keep their times, unless the last shot would become too short.
// from: the length and cuts to start from, so dragging back and forth loses nothing.
export function setLength(clip, seconds, from = clip) {
  let before = 0;
  let cuts = from.cuts.map((cut, index) => ({ ...clip.cuts[index], at: cut.at }));
  if (cuts.length && cuts.at(-1).at > seconds - 1) {
    cuts = cuts.map((cut) => {
      before = Math.round(Math.max(cut.at * seconds / from.seconds, before + 0.1) * 10) / 10;
      return { ...cut, at: before };
    });
  }
  Object.assign(clip, { seconds, cuts });
}

// The rows behind picture 1, 2, 3 of a clip. The same order as on the server.
export function references(film, scene, clip) {
  return [...film.characters.filter((row) => clip.who.includes(row.id)), ...film.places.filter((row) => row.id === scene.place), ...film.objects.filter((row) => clip.objects.includes(row.id))];
}

export const hasPrompt = (clip) => Boolean(clip.prompt && clip.prompt.text.trim());

export const total = (clips) => clips.length ? clips.at(-1).at + clips.at(-1).clip.seconds : 0;

export function clipAt(clips, time) {
  return clips.find((entry) => time < entry.at + entry.clip.seconds - 0.001) || clips.at(-1) || null;
}

export function uses(entry, kind, id) {
  if (kind === "characters") return entry.clip.who.includes(id) || shots(entry.clip).some(({ shot }) => shot.line && shot.line.who === id);
  if (kind === "objects") return entry.clip.objects.includes(id);
  return kind === "places" && entry.scene.place === id;
}

// ---- pictures ----
export const picturesOf = (row, kinds) => (row.pictures || []).filter((picture) => kinds.includes(picture.kind));
export const origin = (row) => picturesOf(row, ["origin"])[0] || null;
export const pictureUrl = (base, id, small = true) => base + "/pictures/" + id + (small ? "/small" : "");

// Marks what a prompt or picture was made from, to notice when that changes afterwards. A sheet is
// made from the picture in use too.
export function mark(text) { // FNV-1a over code points; the server computes the same
  let hash = 2166136261;
  for (const letter of text) hash = Math.imul(hash ^ letter.codePointAt(0), 16777619) >>> 0;
  return hash.toString(16);
}

export const basis = (film, row, want) => mark(JSON.stringify([row.age || "", row.look, film ? film.style : "", want === "sheet" ? row.picture : ""]));

// How the next picture is made: "main" from the description, "fit" from someone in My characters who
// is in this film, or "face" when only the face of someone in My characters is used.
export function making(row) {
  const from = origin(row);
  return !from ? "main" : from.basis === "face" ? "face" : "fit";
}

// The sheet that came along from My characters. It belongs to the original portrait only.
export const originSheet = (row) => picturesOf(row, ["sheet"]).find((picture) => picture.basis === "origin") || null;

export function usePicture(row, id) {
  const from = origin(row);
  const sheet = originSheet(row);
  row.picture = id;
  if (!sheet) return;
  if (from && from.id === id) row.sheet = sheet.id;
  else if (row.sheet === sheet.id) row.sheet = "";
}

// Did the description, the style or (for a sheet) the portrait change after this picture was made?
export function isStale(film, row, name, picture) {
  if (!picture.basis || picture.kind === "origin") return false;
  if (picture.basis === "origin") return row.picture !== (origin(row) || {}).id;
  return picture.basis !== basis(film, row, name);
}

// What a row still needs: "main", "fit", "face", "sheet", or "".
export function needs(kind, row) {
  if (!row.picture) return making(row);
  return kind === "characters" && !row.sheet ? "sheet" : "";
}

// The first picture still to make: people, then places and objects, then the character sheets.
export function missingPicture(film) {
  const rows = ["characters", "places", "objects"].flatMap((kind) => film[kind].map((row) => ({ kind, row, want: needs(kind, row) })));
  return rows.find((entry) => entry.want && entry.want !== "sheet") || rows.find((entry) => entry.want) || null;
}

// The next thing the writer has to do for the first unfinished episode, or null.
export function missing(film) {
  if (!film.episodes.length) return { step: "outline", args: {}, episode: 0 };
  for (const [index, episode] of film.episodes.entries()) {
    const scenes = film.scenes.filter((scene) => scene.episode === episode.id);
    if (!scenes.length) return { step: "scenes", args: { episode: episode.id }, episode: index };
    const scene = scenes.find((candidate) => !candidate.clips.length);
    if (scene) {
      return { step: "clips", args: { scene: scene.id }, episode: index, scene: scenes.indexOf(scene) + 1, scenes: scenes.length };
    }
  }
  return null;
}

// A name is written inside texts too, so a new name replaces the old one there.
export function rename(film, before, after) {
  if (!before.trim() || !after.trim() || before === after) return;
  const pattern = new RegExp("(?<![\\p{L}\\p{N}])" + before.trim().replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "(?![\\p{L}\\p{N}])", "gu");
  const fix = (row, name) => { row[name] = row[name].replace(pattern, () => after.trim()); };
  fix(film, "synopsis");
  [...film.places, ...film.objects].forEach((row) => { fix(row, "name"); fix(row, "look"); });
  film.episodes.forEach((episode) => { fix(episode, "title"); fix(episode, "summary"); });
  film.scenes.forEach((scene) => {
    fix(scene, "name");
    fix(scene, "summary");
    fix(scene, "layout");
    scene.clips.forEach((clip) => {
      fix(clip, "end");
      shots(clip).forEach(({ shot }) => { fix(shot, "what"); if (shot.line) fix(shot.line, "text"); });
    });
  });
}
