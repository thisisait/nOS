<!-- One ToShell message in the chat column. A refusal is shown, never dropped. -->
<script lang="ts">
	import StatusNote from '$lib/components/ui/StatusNote.svelte';
	import Choice from './Choice.svelte';
	import ComponentView from './Component.svelte';
	import DashboardCard from './DashboardCard.svelte';
	import Markdown from './Markdown.svelte';
	import Message from './Message.svelte';
	import { cell, phaseName, type DashboardProps, type ToShell, type ToThalamus } from './wire';
	import { groupChart } from './widgets';

	// onpin: the person clicked "Sem" (the open board) or "Nová plocha" (a new board inside it) under a render serve gave a pin (genui I6).
	// onchoose: the person answered a choice with "Odpovědět"; drawing one sends nothing.
	// onplace: the person clicked "Place here" or "Place on a new board" under an offered dashboard; true when it was placed.
	let {
		msg,
		onpin,
		onchoose,
		onplace,
		onread,
		onsuggest
	}: {
		msg: ToShell;
		onsuggest?: (text: string) => void;
		onread?: (id: string, name: string) => void;
		onpin?: (m: ToShell, fresh: boolean) => void;
		onchoose?: (m: Extract<ToThalamus, { t: 'choice_reply' }>) => Promise<boolean>;
		onplace?: (d: DashboardProps, here: boolean) => boolean;
	} = $props();

	// "Graf": a grouped result drawn as a bar chart of its own rows, no model asked (live 2026-10-18).
	const grouped = $derived(groupChart(msg));
	let charted = $state(false);
</script>

{#snippet pins(m: ToShell)}
	<div class="pin" role="group" aria-label="Připnout na plochu">
		<svg aria-hidden="true" viewBox="0 0 16 16" width="12" height="12"
			><path
				d="M10 1l5 5-2 1-3 3 1 4-1 1-4-4-4 4-1-1 4-4-4-4 1-1 4 1 3-3z"
				fill="currentColor"
			/></svg
		>
		pin
		<button
			type="button"
			aria-label="Připnout sem"
			title="Připnout na tuto plochu"
			onclick={() => onpin?.(m, false)}>Sem</button
		>
		<button
			type="button"
			aria-label="Připnout na novou plochu"
			title="Připnout na novou plochu"
			onclick={() => onpin?.(m, true)}>Nová plocha</button
		>
	</div>
{/snippet}

<div class="msg" data-t={msg.t}>
	{#if msg.t === 'session'}
		<p class="muted">session {msg.session} · {msg.actor} · {msg.model_uri}</p>
	{:else if msg.t === 'text'}
		<!-- Models write markdown in plain text; a string that is not parses to itself. -->
		<Markdown text={msg.text} />
	{:else if msg.t === 'render' && msg.component.kind === 'choice'}
		<Choice choice={msg.component.props} session={msg.session} onreply={onchoose} />
	{:else if msg.t === 'render' && msg.component.kind === 'dashboard'}
		<DashboardCard dashboard={msg.component.props} {onplace} />
	{:else if msg.t === 'render'}
		<ComponentView component={msg.component} {onread} {onsuggest} />
		{#if msg.pin}
			{@render pins(msg)}
			{#if grouped && !charted}
				<button
					type="button"
					class="pin"
					aria-label="Nakreslit graf"
					title="Sloupcový graf z těchto skupin"
					onclick={() => (charted = true)}>Graf</button
				>
			{/if}
			{#if grouped && charted}
				<ComponentView component={grouped.component} />
				{@render pins(grouped)}
			{/if}
		{:else if msg.component.kind === 'chart'}
			<p class="muted">jen náhled — Iris neuvedla zdroj čísel</p>
		{/if}
	{:else if msg.t === 'approval_request'}
		<!-- Only a decided one reaches the log; the waiting one is App's ApprovalCard. -->
		<p class="muted">approval {msg.approval}</p>
		<ComponentView component={msg.component} />
	{:else if msg.t === 'refused'}
		<StatusNote kind="error" title="refused"
			>{#if msg.widget}widget {msg.widget}:
			{/if}{msg.reason}</StatusNote
		>
	{:else if msg.t === 'activity'}
		<!-- App logs only a tool run; every phase goes to the eye. -->
		<p class="muted">→ {phaseName(msg.phase)}</p>
	{:else if msg.t === 'widget'}
		<!-- App routes these to their widget (widgets.ts); drawn here for any other host of a message. -->
		<p class="muted">widget {msg.widget}</p>
		<ComponentView component={msg.component} />
	{:else if msg.t === 'form_result'}
		<p class="muted">widget {msg.widget}: row {msg.row} added (form {msg.form})</p>
	{:else if msg.t === 'working_for'}
		<p class="scope">
			{#if msg.scope === 'all'}working for everything (no wall){:else if msg.scope === 'personal'}working
				on {msg.name} data{:else}working for {msg.name} ({msg.scope.client}){/if}
		</p>
	{:else if msg.t === 'model_options'}
		<!-- App draws these in the header's picker; said here for any other host of a message. -->
		<ul class="muted">
			{#each msg.options as o}<li>
					{o.backend}
					{o.model} · {o.processor} · {o.transfers_outside_eu
						? 'leaves the EU'
						: 'EU'}{#if o.current}
						(current){/if}{#if o.warning}
						— {o.warning}{/if}
				</li>{/each}
			{#each msg.refused as r}<li>not offered: {r}</li>{/each}
		</ul>
	{:else if msg.t === 'table_changed'}
		<p class="muted">table {msg.table} changed (row {msg.row})</p>
	{:else if msg.t === 'said'}
		<p class="said">{msg.text}</p>
	{:else if msg.t === 'interrupted'}
		<!-- v22: the page closed mid-turn; what came before it is what Iris got to. The next turn is the person's. -->
		<p class="interrupted">
			interrupted: the page closed before Iris finished
			<button
				type="button"
				class="pin"
				disabled={!onsuggest}
				onclick={() => onsuggest?.('continue')}>continue</button
			>
		</p>
	{:else if msg.t === 'replay'}
		<!-- App unpacks a replay into its log (resume.ts); drawn here for any other host of a message. -->
		<p class="muted">
			resumed session {msg.session}: {msg.log.map((m) => m.t).join(', ') || 'nothing said yet'}
		</p>
		{#each msg.log as m}<Message msg={m} />{/each}
	{:else if msg.t === 'catalogue'}
		<!-- App keeps it for the composer's marks; said here for any other host of a message. -->
		<ul class="muted">
			{#each msg.tables as t}<li>
					{t.title} ({t.id}): {#each t.columns as c, i}{i ? ', ' : ''}{c.key}{c.label
							? ` (${c.label})`
							: ''}
						{c.kind}{c.options ? ` of ${c.options.join(', ')}` : ''}{/each}
				</li>{/each}
		</ul>
	{:else if msg.t === 'act'}
		<!-- App hands it to the face's limbs; said here for any other host of a message. -->
		<p class="muted">
			act {msg.act}: {msg.app}.{msg.action}
			{Object.entries(msg.params)
				.map(([k, v]) => `${k} ${v}`)
				.join(', ')}
		</p>
	{:else if msg.t === 'state'}
		<!-- nOS.app reads it over the socket; said here for any other host of a message. -->
		<ul class="muted">
			{#each [['halt', msg.halt], ['loops paused', msg.loops_paused]] as const as [name, p]}<li>
					{name}: {p.on === null ? 'UNKNOWN' : p.on ? 'on' : 'off'}{#if p.since}
						since {p.since}{/if}{#if p.reason}
						— {p.reason}{/if} ({p.file})
				</li>{/each}
			{#each msg.organs as o}<li>
					{o.name}: {o.running === null
						? 'UNKNOWN'
						: o.running
							? 'running'
							: 'stopped'}{#if o.pid != null}, pid
						{o.pid}{/if}{#if o.last_exit != null}, last exit {o.last_exit}{/if} ({o.label})
				</li>{/each}
			{#if msg.settings === null}<li>
					settings: UNKNOWN
				</li>{:else}{#each Object.entries(msg.settings) as [k, v]}<li>
						setting {k}: {v === null ? 'UNKNOWN' : JSON.stringify(v)}
					</li>{/each}{/if}
			{#if msg.act}<li>
					act: {msg.act.recorded
						? 'recorded by Wing'
						: `NOT recorded — ${msg.act.why ?? 'Wing did not say why'}`}
				</li>{/if}
		</ul>
	{:else if msg.t === 'questions'}
		<!-- nOS.app answers them natively; said here for any other host of a message. -->
		{#if msg.items.length === 0}<p class="muted">no agent question waits</p>{:else}<ul
				class="muted"
			>
				{#each msg.items as q}<li>
						{#each Object.entries(q) as [k, v], i}{i ? '; ' : ''}{k} {cell(v)}{/each}
					</li>{/each}
			</ul>{/if}
	{:else if msg.t === 'answer_result'}
		<p class="muted">
			answer {msg.uuid}: {msg.outcome === 'answered'
				? 'answered, recorded by Wing'
				: msg.outcome === 'lost'
					? `LOST — ${msg.winning_answer ?? 'another answer'} won first`
					: msg.outcome === 'expired'
						? 'EXPIRED — the deadline passed, the agent took its default'
						: `REFUSED — ${msg.why ?? 'Wing did not say why'}`}
		</p>
	{:else if msg.t === 'approvals_open'}
		<!-- nOS.app badges and announces them; each card is decided in its own session. -->
		{#if msg.items.length === 0}<p class="muted">no card waits for you</p>{:else}<ul class="muted">
				{#each msg.items as a}<li>
						card {a.approval}: {a.tool} in session {a.session}, asked {a.asked_at}
					</li>{/each}
			</ul>{/if}
	{:else if msg.t === 'plan_evidence'}
		<!-- A bench reads it over the socket; said here for any other host of a message. -->
		<ul class="muted">
			<li>
				plan of {msg.session}: {msg.valid === undefined
					? 'never planned'
					: msg.valid
						? 'valid'
						: 'not valid'}{#if msg.registry_hash}, registry {msg.registry_hash}{/if}{#if msg.fallback},
					fell back ({msg.fallback}){/if}
			</li>
			{#if msg.pipeline}<li>pipeline {msg.pipeline}</li>{/if}
			{#if msg.table}<li>
					table {msg.table.said} → {msg.table.id}{#if msg.table.title}
						({msg.table.title}){/if}
				</li>{/if}
			{#if msg.asked}<li>
					asked under {msg.asked.engine}{msg.asked.constrained ? ', constrained' : ''}, primer {msg
						.asked.primer_sha256}{#if msg.asked.grammar_sha256}, grammar {msg.asked
							.grammar_sha256}{/if}, catalogue {msg.asked.catalogue}
					{msg.asked.catalogue_digest}
				</li>{/if}
			{#if msg.plan_run}<li>run by {msg.plan_run}</li>{/if}
			{#if msg.model_calls !== undefined}<li>model calls {msg.model_calls}</li>{/if}
			{#if msg.tokens !== undefined}<li>tokens {msg.tokens}</li>{/if}
		</ul>
	{:else if msg.t === 'workspace'}
		<p class="muted">
			{msg.doc ? 'the workspace the thalamus holds' : 'the thalamus holds no workspace yet'}
		</p>
	{/if}
</div>

<style>
	.msg {
		display: flex;
		flex-direction: column;
		gap: 6px;
	}
	.pin {
		align-self: flex-start;
		display: inline-flex;
		align-items: center;
		gap: 4px;
		border: 1px solid var(--glass-brd);
		background: transparent;
		color: var(--muted);
		border-radius: 6px;
		padding: 1px 6px;
		font-size: 11px;
	}
	.pin button {
		border: 0;
		background: transparent;
		color: inherit;
		font: inherit;
		padding: 0 2px;
		cursor: pointer;
	}
	button.pin {
		font-family: inherit;
		cursor: pointer;
	}
	.pin button:hover,
	button.pin:hover {
		color: var(--accent);
	}
	.said {
		align-self: flex-end;
		margin: 0;
		white-space: pre-wrap;
	}
	.interrupted {
		margin: 0;
		color: var(--warn-ink);
		font-size: 12px;
	}
	.scope {
		margin: 0;
		font-weight: 600;
		font-size: 12px;
	}
	.muted {
		margin: 0;
		color: var(--muted);
		font-size: 11px;
	}
</style>
