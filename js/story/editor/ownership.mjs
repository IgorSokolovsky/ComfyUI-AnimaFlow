// The modules hold one open film, so only one node on the page can show the editor.
export function createOwnership() {
  const nodes = [];
  let owner = null;
  return {
    get owner() { return owner; },
    others: () => nodes.filter((node) => node !== owner),
    add(node) {
      if (!nodes.includes(node)) nodes.push(node);
      owner ||= node;
      return owner === node;
    },
    // True when the editor's node went away.
    remove(node) {
      const at = nodes.indexOf(node);
      if (at >= 0) nodes.splice(at, 1);
      if (owner !== node) return false;
      owner = null;
      return true;
    },
    take(node) {
      const before = owner;
      if (!nodes.includes(node)) nodes.push(node);
      owner = node;
      return before;
    },
    promote() {
      if (owner) return null;
      owner = nodes[0] || null;
      return owner;
    },
  };
}
