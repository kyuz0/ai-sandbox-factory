import type { Draft, Form } from "./types";

export interface DraftIdentity {
	id: string;
	revision: number;
}
export interface DraftStatus {
	identity: DraftIdentity;
	saving: boolean;
	error: string;
}

/** One owned writer: coalesce unsent edits and pause after any failed save. */
export class DraftQueue<Content = Form[]> {
	private latest: Content | null = null;
	private running: Promise<void> | null = null;
	private error = "";

	constructor(
		public identity: DraftIdentity,
		private readonly send: (
			identity: DraftIdentity,
			sections: Content,
		) => Promise<Draft>,
		private readonly changed: (status: DraftStatus) => void,
	) {}

	private notify() {
		this.changed({
			identity: { ...this.identity },
			saving: this.running !== null,
			error: this.error,
		});
	}

	queue(sections: Content) {
		this.latest = structuredClone(sections);
		this.start();
	}

	private start() {
		if (this.running || this.error || this.latest === null) {
			this.notify();
			return;
		}
		this.running = this.drain();
		this.notify();
		void this.running.then(() => {
			this.running = null;
			this.notify();
			this.start();
		});
	}

	private async drain() {
		while (this.latest !== null && !this.error) {
			const sections = this.latest;
			this.latest = null;
			try {
				const saved = await this.send({ ...this.identity }, sections);
				this.identity = { id: saved.id, revision: saved.revision };
			} catch (reason) {
				this.error = reason instanceof Error ? reason.message : String(reason);
				this.latest ??= sections;
			}
		}
	}

	async flush() {
		while (this.running) await this.running;
		if (this.error) throw new Error(this.error);
	}

	retry() {
		this.error = "";
		this.start();
	}

	fork(id: string) {
		if (this.running)
			throw new Error(
				"Wait for the current save before creating a separate draft.",
			);
		this.identity = { id, revision: 0 };
		this.error = "";
		this.start();
	}

	adopt(identity: DraftIdentity) {
		if (this.running || this.latest !== null)
			throw new Error("Finish saving the current draft before replacing it.");
		this.identity = { ...identity };
		this.error = "";
		this.notify();
	}

	discardLocal(identity: DraftIdentity) {
		if (this.running)
			throw new Error(
				"Wait for the current save before discarding local edits.",
			);
		this.latest = null;
		this.error = "";
		this.identity = { ...identity };
		this.notify();
	}

	get pending(): boolean {
		return this.running !== null || this.latest !== null;
	}
	get failure(): string {
		return this.error;
	}
}
