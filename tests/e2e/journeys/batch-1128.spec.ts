/**
 * tests/e2e/journeys/batch-1128.spec.ts — batch 11-28: the layout change a person sees.
 *
 * Row iris-panel-overflows-window (757fc3fc0): in a 1280x720 browser the Iris chat sat past its
 * face window's edge (it fitted window.inner*). The chat's box must lie inside the Iris window,
 * and stay inside when the browser shrinks (the ResizeObserver path). Gated on FACE_E2E=1.
 */
import { test, expect, type Locator, type Page } from '@playwright/test';

const FACE_URL = process.env.FACE_URL ?? `https://os.${process.env.NOS_HOST ?? 'dev.local'}/`;

async function openIris(page: Page): Promise<Locator> {
	const dock = page.getByRole('navigation', { name: 'Dock' });
	await dock.waitFor();
	const tile = dock.getByRole('button', { name: 'Iris', exact: true });
	if (await tile.count()) await tile.first().click();
	else {
		await dock.getByRole('button', { name: 'All apps' }).click();
		await page.getByRole('dialog').getByRole('button', { name: /Iris/ }).first().click();
	}
	const iris = page.getByRole('dialog', { name: 'Iris' });
	await expect(iris.locator('textarea').first()).toBeEnabled({ timeout: 20_000 });
	return iris;
}

async function inside(iris: Locator, chat: Locator, at: string): Promise<void> {
	const w = await iris.boundingBox();
	const c = await chat.boundingBox();
	expect(w && c, `no box at ${at}`).toBeTruthy();
	if (!w || !c) return;
	const slack = 1; // sub-pixel rounding
	expect(c.x, `chat left of the Iris window at ${at}`).toBeGreaterThanOrEqual(w.x - slack);
	expect(c.y, `chat above the Iris window at ${at}`).toBeGreaterThanOrEqual(w.y - slack);
	expect(c.x + c.width, `chat past the right edge at ${at}`).toBeLessThanOrEqual(w.x + w.width + slack);
	expect(c.y + c.height, `chat past the bottom edge at ${at}`).toBeLessThanOrEqual(w.y + w.height + slack);
}

test.describe('batch 11-28 in the face', () => {
	test.skip(process.env.FACE_E2E !== '1', 'FACE_E2E=1 needs a live face + thalamus relay');
	test.use({ viewport: { width: 1280, height: 720 } });

	test('the Iris chat fits its window at 1280x720 and after a shrink', { tag: '@proves:iris-panel-overflows-window' },
		async ({ page }: { page: Page }) => {
			await page.goto(FACE_URL);
			const iris = await openIris(page);
			const chat = iris.locator('section.chat');
			test.skip(!(await chat.isVisible()), 'the Iris chat is closed in this layout: not run');
			await inside(iris, chat, '1280x720');
			await page.setViewportSize({ width: 1024, height: 640 });
			await page.waitForTimeout(500); // the window snaps, then the observer re-clamps
			await inside(iris, chat, '1024x640');
		});
});
