(function () {
    "use strict";

    const root = document.documentElement;

    function setTheme(theme) {
        root.dataset.theme = theme;
        try {
            localStorage.setItem("okn.theme", theme);
        } catch (error) {
            /* localStorage may be disabled */
        }
    }

    const themeButton = document.querySelector("[data-theme-toggle]");
    if (themeButton) {
        themeButton.addEventListener("click", function () {
            setTheme(root.dataset.theme === "dark" ? "light" : "dark");
        });
    }

    const menuButton = document.querySelector("[data-menu-toggle]");
    const sidebar = document.getElementById("sidebar");
    if (menuButton && sidebar) {
        menuButton.addEventListener("click", function () {
            sidebar.classList.toggle("is-open");
        });
        document.addEventListener("click", function (event) {
            if (
                sidebar.classList.contains("is-open") &&
                !sidebar.contains(event.target) &&
                !menuButton.contains(event.target)
            ) {
                sidebar.classList.remove("is-open");
            }
        });
    }

    document.querySelectorAll("[data-dropzone]").forEach(function (zone) {
        const input = zone.querySelector('input[type="file"]');
        if (!input) return;

        ["dragenter", "dragover"].forEach(function (name) {
            zone.addEventListener(name, function (event) {
                event.preventDefault();
                zone.classList.add("is-drag");
            });
        });
        ["dragleave", "drop"].forEach(function (name) {
            zone.addEventListener(name, function (event) {
                event.preventDefault();
                zone.classList.remove("is-drag");
            });
        });
        input.addEventListener("change", function () {
            const label = zone.querySelector("[data-file-name]");
            if (label && input.files && input.files.length) {
                label.textContent = input.files[0].name;
            }
        });
    });

    document.querySelectorAll(".toast").forEach(function (toast) {
        window.setTimeout(function () {
            toast.style.opacity = "0";
            toast.style.transform = "translateY(-6px)";
            window.setTimeout(function () {
                toast.remove();
            }, 220);
        }, 6500);
    });

    const chatInput = document.querySelector('.chat-form textarea[name="question"]');
    document.querySelectorAll("[data-suggest]").forEach(function (button) {
        button.addEventListener("click", function () {
            if (!chatInput) return;
            chatInput.value = button.getAttribute("data-suggest") || "";
            chatInput.focus();
        });
    });

    document.querySelectorAll("textarea[data-autosize]").forEach(function (area) {
        function resize() {
            area.style.height = "auto";
            area.style.height = Math.min(area.scrollHeight, 160) + "px";
        }
        area.addEventListener("input", resize);
        resize();
    });
})();
