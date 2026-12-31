'use strict';

const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const GS = require('../proto/assets/sound-settings.js');

function memoryStorage(seed) {
  const data = Object.assign({}, seed || {});
  return {
    getItem(key) {
      return Object.prototype.hasOwnProperty.call(data, key) ? data[key] : null;
    },
    setItem(key, value) {
      data[key] = String(value);
    },
    dump() {
      return Object.assign({}, data);
    },
  };
}

describe('sound settings defaults', () => {
  it('empty localStorage mutes master, enables every sound toggle, and leaves A-10 off', () => {
    const state = GS.load(memoryStorage());
    assert.equal(state.muted, true);
    assert.equal(state.a10, false);
    for (const id of GS.soundIds()) {
      assert.equal(state.toggles[id], true, id + ' should default on');
    }
    assert.equal(GS.SOUND_REGISTRY[0].id, GS.A10_ID);
  });
});

describe('sound gating', () => {
  it('master mute silences every registered sound', () => {
    const state = GS.defaults();
    state.muted = true;
    for (const id of GS.soundIds()) {
      assert.equal(GS.canPlay(state, id), false, id);
    }
  });

  it('a toggled-off sound stays silent while the others play when unmuted', () => {
    const state = GS.defaults();
    state.muted = false;
    state.toggles.impactHit = false;
    assert.equal(GS.canPlay(state, 'impactHit'), false);
    for (const id of GS.soundIds()) {
      if (id === 'impactHit') continue;
      assert.equal(GS.canPlay(state, id), true, id);
    }
  });
});

describe('sound settings persistence', () => {
  it('survives a reload from the same storage', () => {
    const storage = memoryStorage();
    const first = GS.load(storage);
    first.muted = false;
    first.toggles.wake = false;
    first.toggles.entryBurst = false;
    first.a10 = true;
    GS.save(storage, first);

    const reloaded = GS.load(storage);
    assert.equal(reloaded.muted, false);
    assert.equal(reloaded.toggles.wake, false);
    assert.equal(reloaded.toggles.entryBurst, false);
    assert.equal(reloaded.toggles.impactHit, true);
    assert.equal(reloaded.a10, true);
  });

  it('migrates a saved a10 entry choice to the A-10 toggle on', () => {
    const storage = memoryStorage({
      [GS.STORAGE_KEY]: JSON.stringify({
        muted: true,
        toggles: { impactHit: true },
        entry: 'a10',
      }),
    });
    const state = GS.load(storage);
    assert.equal(state.a10, true);
    assert.equal(GS.entryPlan(state).playFire, true);
  });
});

describe('A-10 render list', () => {
  it('omits Entry burst and App reveal hits when A-10 is off', () => {
    const ids = GS.renderList(GS.defaults()).map((row) => row.id);
    assert.equal(ids[0], 'a10Warthog');
    assert.equal(ids.includes('entryBurst'), false);
    assert.equal(ids.includes('appRevealHits'), false);
    assert.equal(ids.includes('departureWhoosh'), true);
  });

  it('nests Entry burst and App reveal hits under A-10 when it is on', () => {
    const state = GS.defaults();
    state.a10 = true;
    const rows = GS.renderList(state);
    assert.deepEqual(
      rows.slice(0, 3).map((row) => row.id),
      ['a10Warthog', 'entryBurst', 'appRevealHits'],
    );
    assert.equal(rows[1].parent, 'a10Warthog');
    assert.equal(rows[2].parent, 'a10Warthog');
  });
});

describe('server entry timing', () => {
  it('A-10 off selects no entry clips and the original quicker reveal', () => {
    const plan = GS.entryPlan(GS.defaults());
    assert.equal(plan.playFire, false);
    assert.equal(plan.playHits, false);
    assert.equal(plan.silentGap, 0);
    assert.equal(GS.revealGapMs(false), 0);
    assert.equal(plan.waitForCenter, false);
    assert.equal(plan.waitForFire, false);
    assert.ok(GS.defaultPopDelay(5) >= 0.034);
  });

  it('A-10 on selects the burst, hits, and delayed reveal', () => {
    const state = GS.defaults();
    state.a10 = true;
    const plan = GS.entryPlan(state);
    assert.equal(plan.playFire, true);
    assert.equal(plan.playHits, true);
    assert.equal(plan.silentGap, 1.0);
    assert.equal(GS.revealGapMs(true), 1000);
    assert.equal(plan.waitForCenter, true);
    assert.equal(plan.waitForFire, true);
    assert.ok(GS.revealGapMs(true) > GS.revealGapMs(false));
  });

  it('timing follows the A-10 toggle even when muted or child clips are off', () => {
    const state = GS.defaults();
    state.muted = true;
    state.a10 = true;
    state.toggles.entryBurst = false;
    state.toggles.appRevealHits = false;
    const mutedOffChildren = GS.entryPlan(state);
    state.muted = false;
    const openOffChildren = GS.entryPlan(state);
    assert.deepEqual(mutedOffChildren, openOffChildren);
    assert.equal(mutedOffChildren.silentGap, 1.0);
    assert.equal(mutedOffChildren.waitForFire, true);
    state.a10 = false;
    assert.equal(GS.entryPlan(state).silentGap, 0);
  });
});
