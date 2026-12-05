import { createRoot } from "react-dom/client";
import { flushSync } from "react-dom";
import { Commerce } from "./Commerce";
import { Story } from "./Story";

flushSync(() => {
  createRoot(document.getElementById("story-view")).render(<Story />);
  createRoot(document.getElementById("commercial-view")).render(<Commerce />);
});
// These targets are created by React after the browser's initial anchor lookup.
const initial = document.getElementById(location.hash.slice(1));
if (initial) initial.scrollIntoView({ behavior: "instant" });

if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting) {
        entry.target.classList.add("settle-heading");
        observer.unobserve(entry.target);
      }
    }
  });
  document
    .querySelectorAll(".section-head h2,.biz-title")
    .forEach((node) => observer.observe(node));
}
