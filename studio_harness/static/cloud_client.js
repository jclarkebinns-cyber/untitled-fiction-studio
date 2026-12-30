/**
 * Browser Cloud Client for Untitled Fiction Studio.
 *
 * Loaded dynamically ONLY when the studio is running in Cloud Mode (e.g. Cloud Run).
 * Uses Firebase Auth (Google Sign-In + Email/Password) and Firestore Enterprise with
 * real-time `onSnapshot` listeners and offline local cache.
 */

import { initializeApp } from 'https://www.gstatic.com/firebasejs/11.10.0/firebase-app.js';
import {
  getAuth,
  GoogleAuthProvider,
  signInWithPopup,
  signInWithEmailAndPassword,
  createUserWithEmailAndPassword,
  signOut,
  onAuthStateChanged,
} from 'https://www.gstatic.com/firebasejs/11.10.0/firebase-auth.js';
import {
  initializeFirestore,
  getFirestore,
  persistentLocalCache,
  persistentMultipleTabManager,
  collection,
  doc,
  query,
  where,
  onSnapshot,
  setDoc,
  getDocFromServer,
} from 'https://www.gstatic.com/firebasejs/11.10.0/firebase-firestore.js';

export const OperationType = Object.freeze({
  CREATE: 'create',
  UPDATE: 'update',
  DELETE: 'delete',
  LIST: 'list',
  GET: 'get',
  WRITE: 'write',
});

function normalizeVersionId(raw) {
  const s = String(raw || 'v001').trim().toLowerCase();
  const m = s.match(/^v?0*(\d+)$/);
  if (m) return `v${String(parseInt(m[1], 10)).padStart(3, '0')}`;
  return 'v001';
}

function formatVersionLabel(raw) {
  const m = String(raw || 'v1').trim().toLowerCase().match(/^v?0*(\d+)$/);
  return m ? `v${parseInt(m[1], 10)}` : String(raw || 'v1').toLowerCase();
}

function slugifyTitle(title) {
  const s = String(title || '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return (s || 'untitled-piece').slice(0, 90);
}

function sanitizeSlug(slug) {
  const s = String(slug || 'untitled')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return (s || 'untitled').slice(0, 100);
}

function isValidLocalCallback(rawUrl) {
  if (!rawUrl) return false;
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol !== 'http:') return false;
    if (parsed.hostname !== 'localhost' && parsed.hostname !== '127.0.0.1') return false;
    if (parsed.pathname !== '/api/sync/auth-callback') return false;
    return true;
  } catch (_) {
    return false;
  }
}

export function createCloudStudioClient(firebaseConfig, callbacks = {}) {
  const app = initializeApp(firebaseConfig);
  const auth = getAuth(app);
  const dbId = firebaseConfig.firestoreDatabaseId || '(default)';

  let db;
  try {
    db = initializeFirestore(
      app,
      { localCache: persistentLocalCache({ tabManager: persistentMultipleTabManager() }) },
      dbId
    );
  } catch (_) {
    db = getFirestore(app, dbId);
  }

  let currentUser = null;
  let unsubscribePieces = null;
  const remoteDocs = new Map(); // slug -> raw Firestore doc data
  const localDeletedVersions = new Map(); // slug -> { slug, version_id, version_label, text, note }
  let lastDeletedPieceSlug = null;
  let readyResolved = false;
  let resolveReady;
  const authReady = new Promise(resolve => {
    resolveReady = resolve;
  });

  const urlParams = new URLSearchParams(window.location.search);
  const desktopCallback = urlParams.get('desktop_callback') || '';
  const desktopState = urlParams.get('state') || '';
  const hasDesktopHandoff = isValidLocalCallback(desktopCallback) && Boolean(desktopState);
  let desktopHandoffSent = false;

  function emitStatus(patch) {
    if (typeof callbacks.onStatusChange === 'function') {
      callbacks.onStatusChange(patch);
    }
  }

  function handleFirestoreError(error, operationType, path) {
    const u = auth.currentUser;
    const errInfo = {
      error: error instanceof Error ? error.message : String(error),
      operationType,
      path,
      authInfo: {
        userId: u ? u.uid : null,
        email: u ? u.email : null,
        emailVerified: u ? u.emailVerified : null,
        isAnonymous: u ? u.isAnonymous : null,
        tenantId: u ? u.tenantId : null,
        providerInfo:
          u && Array.isArray(u.providerData)
            ? u.providerData.map(p => ({ providerId: p.providerId, email: p.email }))
            : [],
      },
    };
    const serialized = JSON.stringify(errInfo);
    console.error('Firestore Error: ', serialized);
    emitStatus({ state: 'error', last_error: errInfo.error });
    throw new Error(serialized);
  }

  function docToStudioPiece(docData, requestedVersion = null) {
    const slug = sanitizeSlug(docData.slug);
    const versions = Array.isArray(docData.versions) && docData.versions.length
      ? [...docData.versions].sort()
      : ['v001'];
    const normReq = requestedVersion ? normalizeVersionId(requestedVersion) : null;
    const targetV = normReq && versions.includes(normReq) ? normReq : versions[versions.length - 1];
    const rawTexts = docData.versionTexts && typeof docData.versionTexts === 'object' ? docData.versionTexts : {};
    const rawNotes = docData.versionNotes && typeof docData.versionNotes === 'object' ? docData.versionNotes : {};

    const uiTexts = {};
    const uiNotes = {};
    for (const v of versions) {
      const txt = typeof rawTexts[v] === 'string' ? rawTexts[v] : '';
      const lbl = formatVersionLabel(v);
      uiTexts[v] = txt;
      uiTexts[lbl] = txt;
      const ntxt = typeof rawNotes[v] === 'string' ? rawNotes[v] : '';
      uiNotes[v] = ntxt;
      uiNotes[lbl] = ntxt;
    }

    const activeText = typeof rawTexts[targetV] === 'string' ? rawTexts[targetV] : '';
    const seeds = Array.isArray(docData.seeds) ? docData.seeds.map(s => ({ ...s })) : [];

    return {
      slug,
      title: String(docData.title || slug.replace(/-/g, ' ')).toLowerCase(),
      version_id: targetV,
      version_label: formatVersionLabel(targetV),
      versions,
      version_labels: versions.map(formatVersionLabel),
      version_texts: uiTexts,
      version_notes: uiNotes,
      text: activeText,
      seeds,
      updated_at: docData.updatedAt || Date.now(),
    };
  }

  function buildBootstrapPayload() {
    const activeEntries = [];
    for (const [slug, d] of remoteDocs.entries()) {
      if (!d || d.deleted) continue;
      activeEntries.push([slug, d]);
    }
    activeEntries.sort((a, b) => a[0].localeCompare(b[0]));

    const pieces = [];
    const pieceData = {};
    for (const [slug, d] of activeEntries) {
      const p = docToStudioPiece(d);
      pieceData[slug] = p;
      pieces.push({
        slug,
        title: p.title,
        versions: p.versions,
        version_labels: p.version_labels,
        latest_version: p.version_id,
        latest_version_label: p.version_label,
        word_count: (p.text.trim().match(/\S+/g) || []).length,
      });
    }
    return {
      workspace_dir: 'cloud:firestore',
      pieces,
      piece_data: pieceData,
    };
  }

  async function writePieceDoc(slug, data, opType = OperationType.WRITE) {
    if (!currentUser) {
      throw new Error('Please sign in to save your drafts to the cloud.');
    }
    const cleanSlug = sanitizeSlug(slug);
    const docId = `${currentUser.uid}__${cleanSlug}`;
    const docPath = `pieces/${docId}`;
    const now = Date.now();
    const prevDoc = remoteDocs.get(cleanSlug);
    const createdAt = Math.max(1, Number((prevDoc && prevDoc.createdAt) || data.createdAt) || now);
    const updatedAt = Math.max(now, createdAt);

    const versionTexts = {};
    const versions = Array.isArray(data.versions) && data.versions.length
      ? Array.from(new Set(data.versions.map(normalizeVersionId))).sort().slice(-100)
      : ['v001'];
    for (const v of versions) {
      const raw = data.versionTexts && typeof data.versionTexts[v] === 'string' ? data.versionTexts[v] : '';
      versionTexts[v] = raw.trim().slice(0, 500000);
    }

    const versionNotes = {};
    if (data.versionNotes && typeof data.versionNotes === 'object') {
      for (const v of versions) {
        const raw = typeof data.versionNotes[v] === 'string' ? data.versionNotes[v].trim().slice(0, 100000) : '';
        if (raw) versionNotes[v] = raw;
      }
    }

    const seeds = Array.isArray(data.seeds)
      ? data.seeds.slice(0, 500).map(s => ({
          id: String(s.id || `item-${now}`),
          text: String(s.text || '').trim(),
          tag: String(s.tag || 'seed'),
          origin: String(s.origin || 'desk note'),
          version_id: String(s.version_id || 'v1'),
        }))
      : [];

    const deletedSeedIds = Array.isArray(data.deletedSeedIds)
      ? Array.from(new Set(data.deletedSeedIds.map(String))).slice(-500)
      : [];

    const payload = {
      ownerId: currentUser.uid,
      slug: cleanSlug,
      title: (String(data.title || cleanSlug.replace(/-/g, ' ')).trim().toLowerCase() || 'untitled').slice(0, 200),
      versions,
      latestVersion: versions[versions.length - 1],
      versionTexts,
      versionNotes,
      seeds,
      deletedSeedIds,
      deleted: Boolean(data.deleted),
      createdAt,
      updatedAt,
      updatedBy: 'web',
    };

    emitStatus({ state: 'syncing', last_error: '' });
    try {
      await setDoc(doc(db, 'pieces', docId), payload);
      remoteDocs.set(cleanSlug, payload);
      emitStatus({
        state: 'synced',
        last_synced_at: new Date().toISOString(),
        last_error: '',
      });
      return payload;
    } catch (err) {
      handleFirestoreError(err, opType, docPath);
    }
  }

  async function completeDesktopHandoffIfRequested(user) {
    if (!hasDesktopHandoff || desktopHandoffSent || !user) return;
    desktopHandoffSent = true;
    try {
      const idToken = await user.getIdToken(true);
      const refreshToken = user.refreshToken || '';
      const res = await fetch(desktopCallback, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          state: desktopState,
          uid: user.uid,
          email: user.email || '',
          idToken,
          refreshToken,
        }),
      });
      if (res.ok) {
        if (typeof callbacks.onDesktopHandoffResult === 'function') {
          callbacks.onDesktopHandoffResult({ ok: true, email: user.email || '' });
        }
        try {
          window.history.replaceState({}, document.title, window.location.pathname);
        } catch (_) {}
      } else {
        const errData = await res.json().catch(() => ({}));
        if (typeof callbacks.onDesktopHandoffResult === 'function') {
          callbacks.onDesktopHandoffResult({
            ok: false,
            message: errData.message || 'Could not hand credentials back to the MacBook app.',
          });
        }
      }
    } catch (_) {
      if (typeof callbacks.onDesktopHandoffResult === 'function') {
        callbacks.onDesktopHandoffResult({
          ok: false,
          message: 'Could not reach the local MacBook app. Make sure Untitled Fiction Studio is open on your Mac.',
        });
      }
    }
  }

  function attachRealtimeListener(user) {
    if (unsubscribePieces) {
      unsubscribePieces();
      unsubscribePieces = null;
    }
    const q = query(collection(db, 'pieces'), where('ownerId', '==', user.uid));
    let firstSnapshot = true;

    unsubscribePieces = onSnapshot(
      q,
      async snapshot => {
        remoteDocs.clear();
        snapshot.forEach(docSnap => {
          const data = docSnap.data();
          if (data && data.slug) {
            remoteDocs.set(sanitizeSlug(data.slug), data);
          }
        });

        // If brand-new account with zero pieces, bootstrap one clean 'untitled' piece
        const hasActive = Array.from(remoteDocs.values()).some(d => d && !d.deleted);
        if (firstSnapshot && !hasActive) {
          firstSnapshot = false;
          try {
            await writePieceDoc(
              'untitled',
              {
                slug: 'untitled',
                title: 'untitled',
                versions: ['v001'],
                versionTexts: { v001: '' },
                versionNotes: {},
                seeds: [],
                deletedSeedIds: [],
                deleted: false,
              },
              OperationType.CREATE
            );
          } catch (_) {}
        }
        firstSnapshot = false;

        emitStatus({
          signed_in: true,
          email: user.email || '',
          uid: user.uid,
          state: snapshot.metadata.fromCache && !navigator.onLine ? 'offline' : 'synced',
          last_synced_at: new Date().toISOString(),
          last_error: '',
        });

        if (typeof callbacks.onRemotePiecesUpdate === 'function') {
          callbacks.onRemotePiecesUpdate(buildBootstrapPayload());
        }
      },
      err => {
        try {
          handleFirestoreError(err, OperationType.LIST, 'pieces');
        } catch (_) {}
      }
    );
  }

  onAuthStateChanged(auth, async user => {
    currentUser = user || null;
    if (!readyResolved) {
      readyResolved = true;
      resolveReady(currentUser);
    }

    if (!user) {
      if (unsubscribePieces) {
        unsubscribePieces();
        unsubscribePieces = null;
      }
      remoteDocs.clear();
      emitStatus({
        signed_in: false,
        email: '',
        uid: '',
        state: 'signed_out',
        last_error: '',
        desktop_handoff: hasDesktopHandoff,
      });
      return;
    }

    emitStatus({
      signed_in: true,
      email: user.email || '',
      uid: user.uid,
      state: 'syncing',
      last_error: '',
      desktop_handoff: hasDesktopHandoff,
    });

    // Optional connectivity check on authenticated path per Firebase reference
    try {
      await getDocFromServer(doc(db, 'pieces', `${user.uid}__untitled`));
    } catch (err) {
      if (err && String(err.message || '').includes('the client is offline')) {
        console.warn('Firestore client appears offline; using local cache until reconnected.');
      }
    }

    attachRealtimeListener(user);
    await completeDesktopHandoffIfRequested(user);
  });

  window.addEventListener('online', () => {
    if (currentUser) emitStatus({ state: 'synced', last_error: '' });
  });
  window.addEventListener('offline', () => {
    if (currentUser) emitStatus({ state: 'offline' });
  });

  async function signInWithGoogle() {
    const standaloneUrl = new URL(window.location.href);
    if (standaloneUrl.hostname === '127.0.0.1') {
      standaloneUrl.hostname = 'localhost';
      window.location.replace(standaloneUrl.toString());
      return { redirected: true };
    }
    const provider = new GoogleAuthProvider();
    provider.setCustomParameters({ prompt: 'select_account' });
    try {
      const result = await signInWithPopup(auth, provider);
      return { ok: true, user: result.user };
    } catch (err) {
      const code = (err && err.code) || '';
      const needsBrowserLink =
        window.self !== window.top ||
        code === 'auth/popup-blocked' ||
        code === 'auth/popup-closed-by-user' ||
        code === 'auth/cancelled-popup-request' ||
        code === 'auth/unauthorized-domain';
      return {
        ok: false,
        code,
        message: (err && err.message) || 'Google Sign-In failed.',
        needsBrowserLink,
        standaloneUrl: standaloneUrl.toString(),
      };
    }
  }

  async function signInWithEmail(email, password, createAccount = false) {
    const cleanEmail = String(email || '').trim();
    if (!cleanEmail || !password) {
      return { ok: false, message: 'Enter both email and password.' };
    }
    try {
      const fn = createAccount ? createUserWithEmailAndPassword : signInWithEmailAndPassword;
      const result = await fn(auth, cleanEmail, password);
      return { ok: true, user: result.user };
    } catch (err) {
      const code = (err && err.code) || '';
      let msg = (err && err.message) || 'Sign-in failed.';
      if (code === 'auth/operation-not-allowed') {
        msg = 'Email/Password sign-in needs to be enabled once in Firebase Console → Authentication → Sign-in method (Google Sign-In works right now).';
      } else if (code === 'auth/invalid-credential' || code === 'auth/wrong-password' || code === 'auth/user-not-found') {
        msg = 'Incorrect email or password.';
      } else if (code === 'auth/email-already-in-use') {
        msg = 'An account with this email already exists — try Sign In instead.';
      } else if (code === 'auth/weak-password') {
        msg = 'Password should be at least 6 characters.';
      }
      return { ok: false, code, message: msg };
    }
  }

  async function signOutUser() {
    await signOut(auth);
  }

  // ---- Studio REST-Compatible Adapter over Firestore ----

  async function handleApiGet(path) {
    await authReady;
    if (!currentUser) return null;
    const url = new URL(path, window.location.origin);
    if (url.pathname === '/api/bootstrap') {
      return buildBootstrapPayload();
    }
    if (url.pathname === '/api/piece') {
      const slug = sanitizeSlug(url.searchParams.get('slug') || 'untitled');
      const version = url.searchParams.get('version') || null;
      const existing = remoteDocs.get(slug);
      return existing ? docToStudioPiece(existing, version) : null;
    }
    return null;
  }

  async function handleApiPost(path, payload = {}) {
    await authReady;
    if (!currentUser) {
      if (typeof callbacks.onRequireSignIn === 'function') {
        callbacks.onRequireSignIn();
      }
      return { __error: true, status: 401, message: 'Sign in to save changes to your cloud studio.' };
    }

    if (path === '/api/piece' || path === '/api/piece/create') {
      const cleanTitle = String(payload.title || 'untitled').trim().toLowerCase() || 'untitled';
      const baseSlug = slugifyTitle(payload.slug || cleanTitle);
      let finalSlug = baseSlug;
      let counter = 2;
      while (remoteDocs.has(finalSlug)) {
        finalSlug = `${baseSlug}-${counter}`;
        counter += 1;
      }
      const text = String(payload.text || '').trim();
      const saved = await writePieceDoc(
        finalSlug,
        {
          slug: finalSlug,
          title: cleanTitle,
          versions: ['v001'],
          versionTexts: { v001: text },
          versionNotes: {},
          seeds: [],
          deletedSeedIds: [],
          deleted: false,
        },
        OperationType.CREATE
      );
      return { piece: docToStudioPiece(saved, 'v001'), pieces: buildBootstrapPayload().pieces };
    }

    if (path === '/api/piece/rename' || path === '/api/rename-piece') {
      const oldSlug = sanitizeSlug(payload.slug || 'untitled');
      const existing = remoteDocs.get(oldSlug);
      if (!existing) return { __error: true, status: 404, message: `Piece '${oldSlug}' not found.` };

      const newTitle = String(payload.title || payload.new_title || 'untitled').trim().toLowerCase() || 'untitled';
      const baseSlug = slugifyTitle(newTitle);
      let finalSlug = baseSlug;
      if (finalSlug !== oldSlug) {
        let counter = 2;
        while (remoteDocs.has(finalSlug)) {
          finalSlug = `${baseSlug}-${counter}`;
          counter += 1;
        }
        const created = await writePieceDoc(
          finalSlug,
          {
            ...existing,
            slug: finalSlug,
            title: newTitle,
            deleted: false,
            createdAt: existing.createdAt || Date.now(),
          },
          OperationType.CREATE
        );
        await writePieceDoc(oldSlug, { ...existing, deleted: true }, OperationType.UPDATE);
        return {
          old_slug: oldSlug,
          new_slug: finalSlug,
          piece: docToStudioPiece(created),
          pieces: buildBootstrapPayload().pieces,
        };
      }
      const updated = await writePieceDoc(oldSlug, { ...existing, title: newTitle }, OperationType.UPDATE);
      return {
        old_slug: oldSlug,
        new_slug: oldSlug,
        piece: docToStudioPiece(updated),
        pieces: buildBootstrapPayload().pieces,
      };
    }

    if (path === '/api/piece/delete' || path === '/api/delete-piece') {
      const slug = sanitizeSlug(payload.slug || 'untitled');
      const existing = remoteDocs.get(slug);
      if (!existing) return { __error: true, status: 404, message: `Piece '${slug}' not found.` };
      await writePieceDoc(slug, { ...existing, deleted: true }, OperationType.UPDATE);
      lastDeletedPieceSlug = slug;

      let boot = buildBootstrapPayload();
      if (!boot.pieces.length) {
        await writePieceDoc(
          'untitled',
          {
            slug: 'untitled',
            title: 'untitled',
            versions: ['v001'],
            versionTexts: { v001: '' },
            versionNotes: {},
            seeds: [],
            deletedSeedIds: [],
            deleted: false,
          },
          OperationType.CREATE
        );
        boot = buildBootstrapPayload();
      }
      const nextSlug = boot.pieces[0].slug;
      return {
        deleted_piece: { slug, title: existing.title || slug.replace(/-/g, ' ') },
        next_slug: nextSlug,
        piece: boot.piece_data[nextSlug],
        pieces: boot.pieces,
      };
    }

    if (path === '/api/piece/restore' || path === '/api/restore-piece') {
      const slug = sanitizeSlug(payload.slug || lastDeletedPieceSlug || '');
      const existing = remoteDocs.get(slug);
      if (!existing) return { __error: true, status: 404, message: 'Deleted piece not found.' };
      const restored = await writePieceDoc(slug, { ...existing, deleted: false }, OperationType.UPDATE);
      if (lastDeletedPieceSlug === slug) lastDeletedPieceSlug = null;
      return {
        restored_slug: slug,
        piece: docToStudioPiece(restored),
        pieces: buildBootstrapPayload().pieces,
      };
    }

    if (path === '/api/save') {
      const slug = sanitizeSlug(payload.slug || 'untitled');
      const existing = remoteDocs.get(slug) || {
        slug,
        title: slug.replace(/-/g, ' '),
        versions: ['v001'],
        versionTexts: { v001: '' },
        versionNotes: {},
        seeds: [],
        deletedSeedIds: [],
        deleted: false,
        createdAt: Date.now(),
      };
      const versions = Array.isArray(existing.versions) && existing.versions.length ? [...existing.versions] : ['v001'];
      const versionTexts = { ...(existing.versionTexts || { v001: '' }) };
      const versionNotes = { ...(existing.versionNotes || {}) };
      const createSnapshot = Boolean(payload.snapshot);
      const bodyText = String(payload.text || '').trim();

      let targetV;
      if (createSnapshot) {
        const lastNum = versions.reduce((mx, v) => Math.max(mx, parseInt(String(v).replace(/\D/g, ''), 10) || 1), 1);
        targetV = `v${String(lastNum + 1).padStart(3, '0')}`;
        const prevV = versions[versions.length - 1];
        versions.push(targetV);
        versionTexts[targetV] = bodyText;
        if (versionNotes[prevV]) versionNotes[targetV] = versionNotes[prevV];
      } else {
        const reqV = payload.version || payload.version_id ? normalizeVersionId(payload.version || payload.version_id) : null;
        targetV = reqV && versions.includes(reqV) ? reqV : versions[versions.length - 1];
        versionTexts[targetV] = bodyText;
      }

      const saved = await writePieceDoc(
        slug,
        { ...existing, versions, versionTexts, versionNotes, deleted: false },
        remoteDocs.has(slug) ? OperationType.UPDATE : OperationType.CREATE
      );
      return docToStudioPiece(saved, targetV);
    }

    if (path === '/api/delete-version') {
      const slug = sanitizeSlug(payload.slug || 'untitled');
      const existing = remoteDocs.get(slug);
      if (!existing) return { __error: true, status: 404, message: 'Piece not found.' };
      const versions = [...(existing.versions || ['v001'])];
      if (versions.length <= 1) {
        return { __error: true, status: 400, message: 'Cannot delete the only version of a piece.' };
      }
      const reqV = normalizeVersionId(payload.version || payload.version_id || versions[versions.length - 1]);
      const targetV = versions.includes(reqV) ? reqV : versions[versions.length - 1];
      const oldIdx = versions.indexOf(targetV);
      const versionTexts = { ...(existing.versionTexts || {}) };
      const versionNotes = { ...(existing.versionNotes || {}) };
      const deletedInfo = {
        slug,
        version_id: targetV,
        version_label: formatVersionLabel(targetV),
        text: versionTexts[targetV] || '',
        note: versionNotes[targetV] || '',
      };
      localDeletedVersions.set(slug, deletedInfo);
      delete versionTexts[targetV];
      delete versionNotes[targetV];
      const remaining = versions.filter(v => v !== targetV);
      const fallbackV = remaining[Math.max(0, Math.min(oldIdx - 1, remaining.length - 1))];
      const saved = await writePieceDoc(
        slug,
        { ...existing, versions: remaining, versionTexts, versionNotes },
        OperationType.UPDATE
      );
      const out = docToStudioPiece(saved, fallbackV);
      out.deleted_version = deletedInfo;
      return out;
    }

    if (path === '/api/restore-version') {
      const slug = sanitizeSlug(payload.slug || 'untitled');
      const existing = remoteDocs.get(slug);
      if (!existing) return { __error: true, status: 404, message: 'Piece not found.' };
      const cached = localDeletedVersions.get(slug);
      const targetV = normalizeVersionId(payload.version || payload.version_id || (cached && cached.version_id));
      const versions = Array.from(new Set([...(existing.versions || ['v001']), targetV])).sort();
      const versionTexts = { ...(existing.versionTexts || {}) };
      const versionNotes = { ...(existing.versionNotes || {}) };
      versionTexts[targetV] = typeof payload.text === 'string' ? payload.text : (cached ? cached.text : '');
      if (cached && cached.note) versionNotes[targetV] = cached.note;
      localDeletedVersions.delete(slug);
      const saved = await writePieceDoc(
        slug,
        { ...existing, versions, versionTexts, versionNotes },
        OperationType.UPDATE
      );
      return docToStudioPiece(saved, targetV);
    }

    if (path === '/api/notes') {
      const slug = sanitizeSlug(payload.slug || 'untitled');
      const existing = remoteDocs.get(slug);
      if (!existing) return { __error: true, status: 404, message: 'Piece not found.' };
      const versions = existing.versions || ['v001'];
      const reqV = payload.version || payload.version_id ? normalizeVersionId(payload.version || payload.version_id) : null;
      const targetV = reqV && versions.includes(reqV) ? reqV : versions[versions.length - 1];
      const versionNotes = { ...(existing.versionNotes || {}) };
      const cleanNote = String(payload.text || '').trim();
      if (cleanNote) versionNotes[targetV] = cleanNote;
      else delete versionNotes[targetV];
      const saved = await writePieceDoc(slug, { ...existing, versionNotes }, OperationType.UPDATE);
      const p = docToStudioPiece(saved, targetV);
      return {
        version_id: targetV,
        version_label: formatVersionLabel(targetV),
        version_notes: p.version_notes,
      };
    }

    if (path === '/api/seed') {
      const slug = sanitizeSlug(payload.slug || 'untitled');
      const existing = remoteDocs.get(slug);
      if (!existing) return { __error: true, status: 404, message: 'Piece not found.' };
      const seeds = Array.isArray(existing.seeds) ? [...existing.seeds] : [];
      const itemId = `item-${Date.now()}-${String(seeds.length + 1).padStart(2, '0')}`;
      const vLbl = formatVersionLabel(payload.version || payload.version_id || 'v1');
      seeds.unshift({
        id: itemId,
        text: String(payload.text || '').trim(),
        tag: String(payload.tag || 'seed'),
        origin: String(payload.origin || `from ${vLbl}`),
        version_id: vLbl,
      });
      const saved = await writePieceDoc(slug, { ...existing, seeds }, OperationType.UPDATE);
      return { seeds: saved.seeds };
    }

    if (path === '/api/seed-delete') {
      const slug = sanitizeSlug(payload.slug || 'untitled');
      const existing = remoteDocs.get(slug);
      if (!existing) return { __error: true, status: 404, message: 'Piece not found.' };
      const seedId = String(payload.seed_id || payload.id || payload.text || '');
      const seeds = (existing.seeds || []).filter(s => s.id !== seedId && s.text !== seedId);
      const deletedSeedIds = Array.from(new Set([...(existing.deletedSeedIds || []), seedId])).slice(-500);
      const saved = await writePieceDoc(slug, { ...existing, seeds, deletedSeedIds }, OperationType.UPDATE);
      return { seeds: saved.seeds };
    }

    return { __error: true, status: 404, message: `Unknown cloud endpoint: ${path}` };
  }

  return {
    getUser: () => currentUser,
    hasDesktopHandoff: () => hasDesktopHandoff,
    authReady,
    signInWithGoogle,
    signInWithEmail,
    signOut: signOutUser,
    handleApiGet,
    handleApiPost,
  };
}
