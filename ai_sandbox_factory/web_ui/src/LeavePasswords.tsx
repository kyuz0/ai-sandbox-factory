import { useEffect, useRef } from "react";

export function LeavePasswords({
	onKeep,
	onLeave,
	description = "Your API key or AWS password fields will be cleared from this form. Your saved connection draft is kept, and you can reenter credentials later.",
}: {
	onKeep: () => void;
	onLeave: () => void;
	description?: string;
}) {
	const dialog = useRef<HTMLDialogElement>(null);
	useEffect(() => {
		const current = dialog.current,
			previous = document.activeElement;
		current?.showModal();
		return () => {
			current?.close();
			if (previous instanceof HTMLElement && previous.isConnected)
				previous.focus();
		};
	}, []);
	return (
		<dialog
			ref={dialog}
			className="modal"
			aria-labelledby="leave-passwords-title"
			onCancel={(event) => {
				event.preventDefault();
				onKeep();
			}}
		>
			<h2 id="leave-passwords-title">Leave entered credentials behind?</h2>
			<p>{description}</p>
			<div className="modal-actions">
				<button type="button" onClick={onKeep}>
					Keep editing
				</button>
				<button type="button" onClick={onLeave}>
					Leave without passwords
				</button>
			</div>
		</dialog>
	);
}
