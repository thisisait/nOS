import { json } from '@sveltejs/kit';
import * as env from '$app/env/private';

/** Liveness probe — reachable before edge-trust (see hooks.server.ts). The
 *  Dockerfile HEALTHCHECK and the plugin post_compose wait_health hit this.
 *  git_ref: the source ref this container was deployed from (pazny.face compose env), read by
 *  tools/nos_deployed.py so an e2e pass ships only on code that runs (row deployed-ref-ship-rule). */
export function GET() {
	return json({ status: 'ok', service: 'nos-face', git_ref: env.NOS_DEPLOYED_REF || 'unknown' });
}
