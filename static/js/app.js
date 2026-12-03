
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

    // Загрузка и обработка PDF-документов
    document.querySelectorAll("[data-dropzone]").forEach(function (zone) {

        const input = zone.querySelector('input[type="file"]');
        const form = zone.closest("form");

        if (!input || !form) return;

        const selectedFile = form.querySelector("#selected-file");
        const fileName = form.querySelector("#selected-file-name");
        const fileSize = form.querySelector("#selected-file-size");
        const removeButton = form.querySelector("#remove-selected-file");
        const submitButton = form.querySelector("#upload-submit");
        const errorBox = form.querySelector("#upload-error");

        const progressBox = form.querySelector("#upload-progress");
        const progressBar = form.querySelector("#upload-progress-bar");

        const statusTitle = form.querySelector("#upload-status-title");
        const statusDescription = form.querySelector(
            "#upload-status-description"
        );

        const stepOne = form.querySelector("#upload-step-one");
        const stepTwo = form.querySelector("#upload-step-two");
        const stepThree = form.querySelector("#upload-step-three");

        const label = zone.querySelector("[data-file-name]");

        if (!submitButton || !progressBox) return;

        const defaultLabel = label.textContent.trim();
        const defaultButton = submitButton.innerHTML;

        const MAX_SIZE = 100 * 1024 * 1024;

        let isProcessing = false;

        submitButton.disabled = true;

        function showError(message) {
            errorBox.textContent = message;
            errorBox.hidden = false;
        }

        function clearError() {
            errorBox.textContent = "";
            errorBox.hidden = true;
        }

        function resetFile() {
            input.value = "";
            selectedFile.hidden = true;
            submitButton.disabled = true;

            label.textContent = defaultLabel;

            zone.classList.remove("has-file");
        }

        function updateFile() {

            clearError();

            if (!input.files || !input.files.length) {
                resetFile();
                return;
            }

            const file = input.files[0];

            if (!file.name.toLowerCase().endsWith(".pdf")) {
                resetFile();
                showError("Разрешена загрузка только PDF-файлов.");
                return;
            }

            if (file.size > MAX_SIZE) {
                resetFile();
                showError("Размер файла не должен превышать 100 МБ.");
                return;
            }

            if (file.size === 0) {
                resetFile();
                showError("Выбранный файл пуст.");
                return;
            }

            fileName.textContent = file.name;

            fileSize.textContent =
                (file.size / (1024 * 1024)).toFixed(2) + " МБ";

            selectedFile.hidden = false;

            label.textContent = "PDF-файл выбран";

            zone.classList.add("has-file");

            submitButton.disabled = false;
        }

        // Перетаскивание файла без автоматической загрузки
        ["dragenter", "dragover"].forEach(function (name) {

            zone.addEventListener(name, function (event) {

                event.preventDefault();

                if (isProcessing) return;

                zone.classList.add("is-drag");
            });
        });

        zone.addEventListener("dragleave", function (event) {

            event.preventDefault();

            zone.classList.remove("is-drag");
        });

        zone.addEventListener("drop", function (event) {

            event.preventDefault();

            zone.classList.remove("is-drag");

            if (isProcessing) return;

            if (!event.dataTransfer ||
                !event.dataTransfer.files.length) {
                return;
            }

            if (event.dataTransfer.files.length !== 1) {
                showError("Выберите только один PDF-файл.");
                return;
            }

            input.files = event.dataTransfer.files;

            updateFile();
        });

        // Выбор файла без отправки формы
        input.addEventListener("change", function () {

            if (isProcessing) return;

            updateFile();
        });

        // Удаление выбранного файла
        removeButton.addEventListener("click", function () {

            if (isProcessing) return;

            resetFile();
            clearError();
        });

        function unlockForm() {

            isProcessing = false;

            input.disabled = false;
            removeButton.disabled = false;

            submitButton.disabled = !input.files.length;
            submitButton.innerHTML = defaultButton;

            zone.classList.remove("is-processing");

            form.removeAttribute("aria-busy");

            progressBox.hidden = true;
        }

        // Загрузка начинается только после нажатия кнопки
        form.addEventListener("submit", function (event) {

            event.preventDefault();

            if (isProcessing) return;

            updateFile();

            if (!input.files.length) return;

            const formData = new FormData(form);

            isProcessing = true;

            clearError();

            progressBox.hidden = false;

            progressBar.value = 0;

            statusTitle.textContent = "Загрузка документа…";

            statusDescription.textContent =
                "Выполняется передача PDF-файла на сервер.";

            stepOne.className = "upload-step is-active";
            stepTwo.className = "upload-step";
            stepThree.className = "upload-step";

            submitButton.disabled = true;
            removeButton.disabled = true;
            input.disabled = true;

            submitButton.textContent = "Обработка…";

            zone.classList.add("is-processing");

            form.setAttribute("aria-busy", "true");

            const xhr = new XMLHttpRequest();

            xhr.open("POST", form.action || window.location.href);

            xhr.setRequestHeader(
                "X-Requested-With",
                "XMLHttpRequest"
            );

            // Фактический процент передачи файла
            xhr.upload.addEventListener("progress", function (event) {

                if (event.lengthComputable) {

                    const percent = Math.round(
                        event.loaded / event.total * 100
                    );

                    progressBar.value = percent;

                    statusTitle.textContent =
                        "Загрузка документа — " + percent + "%";

                } else {

                    progressBar.removeAttribute("value");
                }
            });

            // Файл передан, ожидаем обработку сервером
            xhr.upload.addEventListener("load", function () {

                stepOne.className = "upload-step is-completed";

                stepTwo.className = "upload-step is-active";

                progressBar.removeAttribute("value");

                statusTitle.textContent =
                    "Распознавание и анализ документа…";

                statusDescription.textContent =
                    "Система распознаёт текст PDF, анализирует " +
                    "сведения и извлекает данные охранного обязательства.";
            });

            // Получение ответа сервера
            xhr.addEventListener("load", function () {

                let response;

                try {
                    response = JSON.parse(xhr.responseText);
                } catch (error) {

                    unlockForm();

                    showError(
                        "Получен неожиданный ответ сервера. " +
                        "Проверьте список документов перед повторной загрузкой."
                    );

                    return;
                }

                if (xhr.status >= 200 &&
                    xhr.status < 300 &&
                    response.redirect_url) {

                    stepOne.className =
                        "upload-step is-completed";

                    stepTwo.className =
                        "upload-step is-completed";

                    stepThree.className =
                        "upload-step is-active";

                    progressBar.value = 100;

                    statusTitle.textContent =
                        "Обработка завершена";

                    statusDescription.textContent =
                        "Открывается карточка документа…";

                    window.location.assign(response.redirect_url);

                } else {

                    unlockForm();

                    showError(
                        response.error ||
                        "Не удалось загрузить документ."
                    );
                }
            });

            xhr.addEventListener("error", function () {

                unlockForm();

                showError(
                    "Соединение с сервером прервано. " +
                    "Проверьте список документов перед повторной загрузкой."
                );
            });

            xhr.addEventListener("abort", function () {

                unlockForm();

                showError("Передача документа прервана.");
            });

            xhr.send(formData);
        });

        // Восстановление формы при возврате на страницу
        window.addEventListener("pageshow", function (event) {

            if (!event.persisted) return;

            unlockForm();
            updateFile();
        });

        updateFile();
    });
    
    document.querySelectorAll("table.js-col-sort").forEach(function (table) {
        const headRow = table.tHead && table.tHead.rows[0];
        if (!headRow) return;
        Array.from(headRow.cells).forEach(function (cell, index) {
            if (cell.dataset.sort === "off") return;
            cell.classList.add("is-sortable");
            cell.addEventListener("click", function () {
                const tbody = table.tBodies[0];
                if (!tbody) return;
                const desc = cell.dataset.dir === "asc";
                Array.from(headRow.cells).forEach(function (other) {
                    delete other.dataset.dir;
                    other.classList.remove("is-asc", "is-desc");
                });
                cell.dataset.dir = desc ? "desc" : "asc";
                cell.classList.add(desc ? "is-desc" : "is-asc");
                const groups = rowGroups(tbody);
                groups.sort(function (left, right) {
                    return compareCells(left[0], right[0], index, desc);
                });
                groups.forEach(function (group) {
                    group.forEach(function (row) {
                        tbody.appendChild(row);
                    });
                });
            });
        });
    });

    function compareCells(left, right, index, desc) {
        const a = sortKey(left, index);
        const b = sortKey(right, index);
        if (a.kind === "empty" && b.kind === "empty") return 0;
        if (a.kind === "empty") return 1;
        if (b.kind === "empty") return -1;
        if (a.value === b.value) return 0;
        const order = a.value > b.value ? 1 : -1;
        return desc ? -order : order;
    }

    function sortKey(row, index) {
        const cell = row.cells[index];
        const text = (cell ? cell.textContent : "").replace(/\s+/g, " ").trim();
        if (!text || text === "—" || text === "-") return { kind: "empty", value: "" };
        const number = text.match(/^№\s*(\d+)/);
        if (number) return { kind: "num", value: Number(number[1]) };
        if (/^\d+$/.test(text)) return { kind: "num", value: Number(text) };
        const day = text.match(/^(\d{2})\.(\d{2})\.(\d{4})/);
        if (day) return { kind: "date", value: day[3] + day[2] + day[1] };
        return { kind: "text", value: text.toLocaleLowerCase("ru") };
    }

    function rowGroups(tbody) {
        const rows = Array.from(tbody.rows);
        const groups = [];
        let index = 0;
        while (index < rows.length) {
            const span = Math.max.apply(
                null,
                Array.from(rows[index].cells).map(function (cell) {
                    return cell.rowSpan || 1;
                })
            );
            groups.push(rows.slice(index, index + span));
            index += span;
        }
        return groups;
    }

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
