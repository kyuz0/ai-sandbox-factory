import { useCallback, useLayoutEffect, useRef, useState } from "react";

/** Bring an action's error into view, including repeated identical failures. */
export function useActionError<Element extends HTMLElement>() {
	const [feedback, setFeedback] = useState({ message: "", sequence: 0 });
	const errorRef = useRef<Element>(null);
	const setError = useCallback((message: string) => {
		setFeedback((current) => ({ message, sequence: current.sequence + 1 }));
	}, []);
	useLayoutEffect(() => {
		const element = errorRef.current;
		if (!feedback.message || !element?.isConnected) return;
		element.focus({ preventScroll: true });
		element.scrollIntoView({ block: "start", behavior: "instant" });
	}, [feedback]);
	return [feedback.message, setError, errorRef] as const;
}
