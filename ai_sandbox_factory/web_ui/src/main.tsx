import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./style.css";

const root = document.getElementById("root");
if (!root)
	throw new Error("The Factory application root is missing. Reload the page.");
createRoot(root).render(<App />);
