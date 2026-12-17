/**
 * Booking guide: the step to do now is open, the others are one line each.
 * A click (or Enter) on a step's heading, or on its number in the bar, opens and closes it.
 */
function toggle(target) {
    const guide = target.closest?.(".o_ufi_guide");
    if (!guide || target.closest("a")) {
        return false;
    }
    let step = target.closest(".o_ufi_ghead")?.closest(".o_ufi_gstep");
    const item = target.closest(".o_ufi_gbar_item");
    if (item) {
        step = guide.querySelectorAll(".o_ufi_gstep")[[...item.parentElement.children].indexOf(item)];
        step?.classList.add("o_ufi_open");
        step?.scrollIntoView({ block: "nearest", behavior: "smooth" });
        return true;
    }
    step?.classList.toggle("o_ufi_open");
    return Boolean(step);
}

document.addEventListener("click", (ev) => toggle(ev.target));
document.addEventListener("keydown", (ev) => {
    if ((ev.key === "Enter" || ev.key === " ") && ev.target.matches?.(".o_ufi_ghead") && toggle(ev.target)) {
        ev.preventDefault();
    }
});
