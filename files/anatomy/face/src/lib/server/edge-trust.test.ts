import { describe, expect, it, vi } from 'vitest';

/** The BFF believes X-Authentik-* only with the edge token; no token configured = refuse, never trust. */
const ENV = vi.hoisted(() => ({}) as Record<string, string>);
vi.mock('$app/env/private', () => new Proxy(ENV, { has: () => true }));

import { handle } from '../../hooks.server';

const FORGED = {
	'x-authentik-uid': 'x',
	'x-authentik-username': 'akadmin',
	'x-authentik-groups': 'nos-admins'
};

async function call(path: string, headers: Record<string, string>) {
	const request = new Request(`https://face.test${path}`, { headers });
	const event = { request, url: new URL(request.url), locals: {} } as never;
	return handle({ event, resolve: async () => new Response('ok') } as never);
}

describe('edge trust', () => {
	it('refuses forged headers when FACE_EDGE_TOKEN is unset', async () => {
		delete ENV.FACE_EDGE_TOKEN;
		expect((await call('/bff/me', FORGED)).status).toBe(403);
	});

	it('refuses forged headers without the token', async () => {
		ENV.FACE_EDGE_TOKEN = 't0ken';
		expect((await call('/bff/me', FORGED)).status).toBe(403);
	});

	it('believes the headers through the edge', async () => {
		ENV.FACE_EDGE_TOKEN = 't0ken';
		expect((await call('/bff/me', { ...FORGED, 'x-face-edge-token': 't0ken' })).status).toBe(200);
	});

	it('keeps /health reachable without the token', async () => {
		delete ENV.FACE_EDGE_TOKEN;
		expect((await call('/health', {})).status).toBe(200);
	});
});
