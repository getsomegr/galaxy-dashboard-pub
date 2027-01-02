'use strict';

const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const html = fs.readFileSync(path.join(__dirname, '..', 'proto/index.html'), 'utf8');

function sliceBetween(start, end) {
  const i = html.indexOf(start);
  const j = html.indexOf(end, i + start.length);
  assert.ok(i >= 0, 'missing ' + start);
  assert.ok(j > i, 'missing end for ' + start);
  return html.slice(i, j);
}

const source = [
  sliceBetween('function focusSys(k){', 'function selectApp(a){'),
  sliceBetween('function back(){', '/* ---------- knock:'),
  sliceBetween('function syncLevel(){', '/* ---------- update ---------- */'),
  sliceBetween('function hitTest(x,y){', 'function hover(){'),
  sliceBetween('function clickAt(x,y){', "$('#crumb').addEventListener('click'"),
  sliceBetween('function structApp(a){', 'function portsHTML(a){'),
  html.includes('function backToHost(')
    ? sliceBetween('function backToHost(', 'function focusSys(k){')
    : '',
].join('\n');

function makeApp(id, x, y) {
  return {
    k: 'prism',
    id,
    label: id,
    x,
    y,
    size: 36,
    q: 1,
    vis: 1,
    o: { st: 'ok' },
    raw: { members: [{ name: id }] },
  };
}

function harness(opts) {
  const options = Object.assign({ port: false, level: 3 }, opts || {});
  const crumb = { innerHTML: '', addEventListener() {} };
  const hint = { classList: { toggle() {} } };
  const body = {
    classList: {
      removed: [],
      added: [],
      remove(...names) { this.removed.push(...names); },
      add(...names) { this.added.push(...names); },
    },
  };
  const pw = { classList: { remove() {} } };
  const apps = [makeApp('immich', 560, 400), makeApp('jellyfin', 440, 400)];
  const context = {
    S: {
      open: true,
      focus: options.level >= 2 ? 'prism' : null,
      level: options.level,
      b: { x: 20, y: 880 },
      bR: 12,
    },
    L: { port: !!options.port },
    VS: 1,
    MK: ['aurora', 'prism', 'ember'],
    MACH: {
      aurora: { order: [], st: 'ok' },
      prism: { order: apps, st: 'ok', inflight: false },
      ember: { order: [], st: 'ok' },
    },
    SYS: {
      aurora: { sx: 80, sy: 180, ss: 0.5, sun: 72, p: 1, dock: 1, outer: 92 },
      prism: { sx: 500, sy: 400, ss: 1, sun: 78, p: 1, dock: 0, outer: 92, sz: 1, fa: 1 },
      ember: { sx: 80, sy: 280, ss: 0.5, sun: 66, p: 1, dock: 1, outer: 92 },
    },
    MLABEL: { aurora: 'AURORA', prism: 'PRISM', ember: 'EMBER' },
    appSel: options.level >= 3 ? apps[0] : null,
    sheetOpen: false,
    tall: false,
    panelDirty: false,
    panelKey: '',
    dirty: false,
    document: { body },
    pw,
    $: (sel) => (sel === '#crumb' ? crumb : hint),
    esc: (s) => String(s == null ? '' : s),
    lerp: (a, b, t) => a + (b - a) * t,
    stopDetail() {},
    resetArrivals() {},
    evHold() { return false; },
    evCancel() {},
    knock() {},
    prepareArrival() {},
    pollMachine() {},
    collapseAll() {
      context.S.open = false;
      context.S.focus = null;
      context.appSel = null;
      context.syncLevel();
    },
    closeSheets() {
      context.sheetOpen = false;
      context.tall = false;
    },
    openAll() { context.S.open = true; },
    selectApp(a) { context.appSel = a; context.syncLevel(); },
    glyphHTML: () => '',
    openBtnHTML: () => '',
    linksHTML: () => '',
  };
  vm.createContext(context);
  vm.runInContext(source + '\nthis.hitTest=hitTest;this.clickAt=clickAt;this.back=back;this.focusSys=focusSys;this.syncLevel=syncLevel;this.structApp=structApp;this.backToHost=typeof backToHost==="function"?backToHost:null;', context);
  context.syncLevel();
  return { context, crumb, apps };
}

function state(context) {
  return {
    level: context.S.level,
    focus: context.S.focus,
    open: context.S.open,
    app: context.appSel ? context.appSel.id : null,
  };
}

describe('empty space goes up one rung', () => {
  it('from an app returns to that machine with no app selected', () => {
    const { context } = harness({ level: 3 });
    context.clickAt(30, 40);
    assert.deepEqual(state(context), { level: 2, focus: 'prism', open: true, app: null });
  });

  it('from a machine returns to the servers', () => {
    const { context } = harness({ level: 2 });
    context.clickAt(30, 40);
    assert.deepEqual(state(context), { level: 1, focus: null, open: true, app: null });
  });

  it('from the servers returns to the galaxy', () => {
    const { context } = harness({ level: 1 });
    context.S.focus = null;
    context.appSel = null;
    context.syncLevel();
    context.clickAt(30, 40);
    assert.equal(context.S.open, false);
    assert.equal(context.S.level, 0);
    assert.equal(context.appSel, null);
  });
});

describe('machine and host-name controls while an app is open', () => {
  it('clicking the current machine returns to that machine with no app selected', () => {
    const { context } = harness({ level: 3 });
    const hit = context.hitTest(500, 400);
    assert.equal(hit.t, 'sys');
    assert.equal(hit.k, 'prism');
    context.clickAt(500, 400);
    assert.deepEqual(state(context), { level: 2, focus: 'prism', open: true, app: null });
  });

  it('clicking the focused host label returns to that machine', () => {
    const { context } = harness({ level: 3 });
    const s = context.SYS.prism;
    const labelY = s.sy + s.sun * s.ss * 0.72;
    context.clickAt(s.sx, labelY);
    assert.deepEqual(state(context), { level: 2, focus: 'prism', open: true, app: null });
  });

  it('breadcrumb host name is a control that returns to the machine', () => {
    const { context, crumb } = harness({ level: 3 });
    assert.match(crumb.innerHTML, /data-host-back/);
    assert.match(crumb.innerHTML, /PRISM/);
    assert.equal(typeof context.backToHost, 'function');
    context.backToHost();
    assert.deepEqual(state(context), { level: 2, focus: 'prism', open: true, app: null });
  });

  it('app panel host-name control returns to the machine', () => {
    const { context, apps } = harness({ level: 3 });
    const markup = context.structApp(apps[0]);
    assert.match(markup, /data-host-back/);
    assert.match(markup, /PRISM/);
    context.backToHost();
    assert.deepEqual(state(context), { level: 2, focus: 'prism', open: true, app: null });
  });
});

describe('other navigation stays intact', () => {
  it('clicking a different host still switches hosts', () => {
    const { context } = harness({ level: 3 });
    context.clickAt(80, 180);
    assert.equal(context.S.focus, 'aurora');
    assert.equal(context.appSel, null);
    assert.equal(context.S.level, 2);
  });

  it('Escape/back from an app still returns to the machine', () => {
    const { context } = harness({ level: 3 });
    context.back();
    assert.deepEqual(state(context), { level: 2, focus: 'prism', open: true, app: null });
  });

  it('clicking another app still switches containers', () => {
    const { context, apps } = harness({ level: 3 });
    context.clickAt(apps[1].x, apps[1].y);
    assert.equal(context.appSel.id, 'jellyfin');
    assert.equal(context.S.level, 3);
    assert.equal(context.S.focus, 'prism');
  });
});
