
(function () {
    "use strict";

    const root = document.documentElement;

    // Переключение светлой и тёмной темы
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
            setTheme(
                root.dataset.theme === "dark" ? "light" : "dark"
            );
        });
    }

    // Боковое меню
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

    // Загрузка файлов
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

    // Всплывающие уведомления на остальных страницах
    document.querySelectorAll(".toast").forEach(function (toast) {
        window.setTimeout(function () {
            toast.style.opacity = "0";
            toast.style.transform = "translateY(-6px)";

            window.setTimeout(function () {
                toast.remove();
            }, 220);

        }, 6500);
    });

    // Подсказки чата
    const chatInput = document.querySelector(
        '.chat-form textarea[name="question"]'
    );

    document.querySelectorAll("[data-suggest]").forEach(function (button) {
        button.addEventListener("click", function () {
            if (!chatInput) return;

            chatInput.value =
                button.getAttribute("data-suggest") || "";

            chatInput.focus();
        });
    });

    // Автоматическое изменение высоты текстового поля
    document.querySelectorAll("textarea[data-autosize]").forEach(function (area) {

        function resize() {
            area.style.height = "auto";
            area.style.height =
                Math.min(area.scrollHeight, 160) + "px";
        }

        area.addEventListener("input", resize);
        resize();
    });

    // Повторное извлечение данных документа
    const extractionForm = document.getElementById("extraction-form");
    const orderForm = document.getElementById("order-form");
    const retryButton = document.getElementById("retry-extraction");
    const extractionProgress = document.getElementById("extraction-progress");

    if (extractionForm && orderForm && retryButton && extractionProgress) {

        let isProcessing = false;
        let hasChanges = false;

        // Отслеживание ручного изменения полей
        orderForm.addEventListener("input", function () {
            hasChanges = true;
        });

        extractionForm.addEventListener("submit", function (event) {

            // Защита от повторного запуска
            if (isProcessing) {
                event.preventDefault();
                return;
            }

            // Предупреждение о потере ручных изменений
            if (hasChanges) {
                const confirmed = window.confirm(
                    "Вы изменили сведения в карточке. " +
                    "Повторное извлечение может заменить введённые данные. " +
                    "Продолжить?"
                );

                if (!confirmed) {
                    event.preventDefault();
                    return;
                }
            }

            isProcessing = true;

            // Показываем уведомление о выполнении операции
            extractionProgress.hidden = false;

            // Скрываем предыдущие уведомления
            orderForm.querySelectorAll(".document-notice").forEach(
                function (notice) {
                    if (notice !== extractionProgress) {
                        notice.hidden = true;
                    }
                }
            );

            // Блокируем кнопки на время обработки
            orderForm.querySelectorAll("button").forEach(
                function (button) {
                    button.disabled = true;
                }
            );

            retryButton.disabled = true;
            retryButton.textContent = "Извлечение данных…";

            orderForm.setAttribute("aria-busy", "true");
        });

        // Восстановление кнопок при возврате назад
        window.addEventListener("pageshow", function (event) {
            if (!event.persisted) return;

            isProcessing = false;
            extractionProgress.hidden = true;

            orderForm.querySelectorAll("button").forEach(
                function (button) {
                    button.disabled = false;
                }
            );

            orderForm.querySelectorAll(".document-notice").forEach(
                function (notice) {
                    if (notice !== extractionProgress) {
                        notice.hidden = false;
                    }
                }
            );

            retryButton.disabled = false;
            retryButton.textContent = "Повторить извлечение данных";

            orderForm.removeAttribute("aria-busy");
        });
    }

})();
