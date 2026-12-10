import { useCallback } from "react";

const activeFooters = new Set<HTMLElement>();

function reserveViewport() {
	const blocked = Array.from(activeFooters)
		.filter(
			(element) =>
				element.isConnected &&
				getComputedStyle(element).visibility !== "hidden",
		)
		.map((element) => element.getBoundingClientRect())
		.filter(
			(rectangle) =>
				rectangle.width > 0 &&
				rectangle.height > 0 &&
				rectangle.top < window.innerHeight &&
				rectangle.bottom > 0,
		)
		.map((rectangle) => window.innerHeight - rectangle.top + 20);
	document.documentElement.style.setProperty(
		"--draft-scroll-reserve",
		`${Math.max(0, ...blocked)}px`,
	);
}

/** Reserve the measured action footer height, including wrapped narrow layouts. */
export function useFooterSpace(enabled = true, revealFocusedOnResize = false) {
	return useCallback(
		(element: HTMLElement | null) => {
			if (!element || !enabled) return;
			const page = element.closest<HTMLElement>(".settings-page");
			let frame = 0;
			activeFooters.add(element);
			const sync = () => {
				if (!activeFooters.has(element) || !element.isConnected) return;
				element
					?.closest<HTMLElement>(".settings-page")
					?.style.setProperty(
						"--draft-footer-height",
						`${element.getBoundingClientRect().height}px`,
					);
				reserveViewport();
			};
			const observer = new ResizeObserver(sync);
			observer.observe(element);
			const resize = () => {
				sync();
				if (!revealFocusedOnResize) return;
				cancelAnimationFrame(frame);
				frame = requestAnimationFrame(() => {
					if (!activeFooters.has(element) || !element.isConnected) return;
					const focused = document.activeElement;
					if (
						!(focused instanceof HTMLElement) ||
						!page?.contains(focused) ||
						element.contains(focused) ||
						focused.closest("dialog")
					)
						return;
					const field = focused.getBoundingClientRect(),
						footer = element.getBoundingClientRect();
					if (field.top < footer.bottom && field.bottom > footer.top - 6)
						window.scrollBy(0, field.bottom - footer.top + 8);
				});
			};
			window.addEventListener("resize", resize);
			sync();
			return () => {
				activeFooters.delete(element);
				observer.disconnect();
				window.removeEventListener("resize", resize);
				cancelAnimationFrame(frame);
				page?.style.removeProperty("--draft-footer-height");
				reserveViewport();
			};
		},
		[enabled, revealFocusedOnResize],
	);
}
