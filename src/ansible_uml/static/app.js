// Ansible Visualizer – Tabs, Theme und Diagramm-Funktionen (ohne Framework).

const darkQuery = window.matchMedia("(prefers-color-scheme: dark)");

let panZoom = null;
let lastSvg = "";
let currentSource = "";

/* ---------- Theme ---------- */

function effectiveTheme() {
    return document.documentElement.dataset.theme || (darkQuery.matches ? "dark" : "light");
}

function applyTheme() {
    const theme = effectiveTheme();
    document.documentElement.dataset.effectiveTheme = theme;
    const toggle = document.getElementById("theme-toggle");
    if (toggle) {
        const label = theme === "dark" ? "Helles Theme verwenden" : "Dunkles Theme verwenden";
        toggle.title = label;
        toggle.setAttribute("aria-label", label);
    }
    mermaid.initialize({
        startOnLoad: false,
        securityLevel: "strict",
        maxTextSize: 500000,
        maxEdges: 5000,
        theme: theme === "dark" ? "dark" : "default",
        // Subgraphs an die Flächenfarben aus style.css angleichen
        themeVariables: theme === "dark"
            ? { clusterBkg: "#252932", clusterBorder: "#343944", lineColor: "#9aa2b1" }
            : {}
    });
}

function toggleTheme() {
    const next = effectiveTheme() === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("theme", next);
    applyTheme();
    if (currentSource) {
        renderDiagram(currentSource);
    }
}

darkQuery.addEventListener("change", () => {
    if (!document.documentElement.dataset.theme) {
        applyTheme();
        if (currentSource) {
            renderDiagram(currentSource);
        }
    }
});

/* ---------- Tabs ---------- */

function activateTab(tab, focus = false) {
    const tabs = document.querySelectorAll('[role="tab"]');
    tabs.forEach(t => {
        const selected = t === tab;
        t.setAttribute("aria-selected", String(selected));
        t.tabIndex = selected ? 0 : -1;
        document.getElementById(t.getAttribute("aria-controls")).hidden = !selected;
    });
    if (focus) {
        tab.focus();
    }
    // svg-pan-zoom misst beim Einblenden neu, sonst passt das Diagramm nicht
    if (tab.id === "tab-diagram" && panZoom) {
        panZoom.resize();
        panZoom.fit();
        panZoom.center();
    }
}

function initTabs() {
    const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
    tabs.forEach(tab => tab.addEventListener("click", () => activateTab(tab)));

    document.querySelector('[role="tablist"]').addEventListener("keydown", event => {
        const enabled = tabs.filter(t => !t.disabled);
        const index = enabled.indexOf(document.activeElement);
        if (index < 0) {
            return;
        }
        let target = null;
        switch (event.key) {
            case "ArrowRight": target = enabled[(index + 1) % enabled.length]; break;
            case "ArrowLeft": target = enabled[(index - 1 + enabled.length) % enabled.length]; break;
            case "Home": target = enabled[0]; break;
            case "End": target = enabled[enabled.length - 1]; break;
            default: return;
        }
        event.preventDefault();
        activateTab(target, true);
    });
}

/* ---------- Auswahl ---------- */

function setChecked(name, checked) {
    document.querySelectorAll(`input[name="${name}"]`).forEach(cb => cb.checked = checked);
}

/* ---------- Diagramm ---------- */

function diagramSource() {
    return document.getElementById("mermaid-container").getAttribute("data-diagram");
}

async function renderDiagram(source) {
    currentSource = source;
    const container = document.getElementById("mermaid-container");
    try {
        const { svg } = await mermaid.render("mermaid-svg", source);
        lastSvg = svg;
        container.innerHTML = svg;
    } catch (error) {
        console.error("Mermaid-Fehler:", error);
        container.textContent = "Diagramm konnte nicht gerendert werden: " + error;
        return;
    }
    const svgElement = container.querySelector("svg");
    svgElement.style.maxWidth = "none";
    svgElement.setAttribute("width", "100%");
    svgElement.setAttribute("height", "100%");
    if (panZoom) {
        panZoom.destroy();
    }
    panZoom = svgPanZoom(svgElement, {
        controlIconsEnabled: true,
        fit: true,
        center: true,
        minZoom: 0.1,
        maxZoom: 20
    });
}

function changeLayout(newLayout) {
    renderDiagram(diagramSource().replace(/^graph \w+/, "graph " + newLayout));
}

function download(filename, href) {
    const link = document.createElement("a");
    link.download = filename;
    link.href = href;
    link.click();
}

function downloadSVG() {
    const blob = new Blob([lastSvg], { type: "image/svg+xml" });
    const url = URL.createObjectURL(blob);
    download("diagram.svg", url);
    URL.revokeObjectURL(url);
}

function downloadPNG() {
    if (panZoom) {
        panZoom.reset();
    }
    htmlToImage.toPng(document.getElementById("mermaid-container"))
        .then(dataUrl => download("diagram.png", dataUrl))
        .catch(error => {
            console.error("Fehler beim Export:", error);
            alert("Export fehlgeschlagen. Bitte Diagramm prüfen.");
        });
}

async function copySource() {
    const source = currentSource || diagramSource();
    try {
        await navigator.clipboard.writeText(source);
    } catch (error) {
        // Fallback ohne Clipboard-API (z. B. kein HTTPS)
        const textarea = document.createElement("textarea");
        textarea.value = source;
        document.body.appendChild(textarea);
        textarea.select();
        document.execCommand("copy");
        textarea.remove();
    }
    const status = document.getElementById("copy-status");
    status.textContent = "Kopiert";
    setTimeout(() => status.textContent = "", 2000);
}

/* ---------- Start ---------- */

document.addEventListener("DOMContentLoaded", () => {
    applyTheme();
    initTabs();
    document.getElementById("theme-toggle").addEventListener("click", toggleTheme);
    if (document.getElementById("mermaid-container")) {
        renderDiagram(diagramSource());
    }
});
