(function () {
    "use strict";

    const stage = document.querySelector("[data-map]");
    const dataNode = document.getElementById("map-points");
    if (!stage || !dataNode) return;

    let points = [];
    try {
        points = JSON.parse(dataNode.textContent || "[]");
    } catch (error) {
        points = [];
    }
    if (!points.length) return;

    const tiles = stage.querySelector("[data-map-tiles]");
    const markers = stage.querySelector("[data-map-markers]");
    const tileSize = 256;
    let zoom = 11;
    let centerX = 0;
    let centerY = 0;
    let moved = false;

    function worldX(lon, z) {
        return ((lon + 180) / 360) * Math.pow(2, z) * tileSize;
    }

    function worldY(lat, z) {
        const rad = (lat * Math.PI) / 180;
        const merc = Math.log(Math.tan(Math.PI / 4 + rad / 2));
        return ((1 - merc / Math.PI) / 2) * Math.pow(2, z) * tileSize;
    }

    function fit() {
        let minLat = 90;
        let maxLat = -90;
        let minLon = 180;
        let maxLon = -180;
        points.forEach(function (point) {
            minLat = Math.min(minLat, point.lat);
            maxLat = Math.max(maxLat, point.lat);
            minLon = Math.min(minLon, point.lon);
            maxLon = Math.max(maxLon, point.lon);
        });
        const width = stage.clientWidth || 640;
        const height = stage.clientHeight || 520;
        let chosen = 6;
        for (let level = 14; level >= 6; level -= 1) {
            const dx = Math.abs(worldX(maxLon, level) - worldX(minLon, level));
            const dy = Math.abs(worldY(minLat, level) - worldY(maxLat, level));
            if (dx < width - 80 && dy < height - 80) {
                chosen = level;
                break;
            }
        }
        zoom = chosen;
        centerX = worldX((minLon + maxLon) / 2, zoom);
        centerY = worldY((minLat + maxLat) / 2, zoom);
        render();
    }

    function render() {
        const width = stage.clientWidth;
        const height = stage.clientHeight;
        const left = centerX - width / 2;
        const top = centerY - height / 2;
        const x0 = Math.floor(left / tileSize);
        const x1 = Math.floor((left + width) / tileSize);
        const y0 = Math.floor(top / tileSize);
        const y1 = Math.floor((top + height) / tileSize);
        const n = Math.pow(2, zoom);
        const needed = new Set();
        tiles.style.transform = "";
        markers.style.transform = "";
        for (let x = x0; x <= x1; x += 1) {
            for (let y = y0; y <= y1; y += 1) {
                if (y < 0 || y >= n) continue;
                const key = zoom + "/" + x + "/" + y;
                needed.add(key);
                let img = tiles.querySelector('[data-key="' + key + '"]');
                if (!img) {
                    const wrapped = ((x % n) + n) % n;
                    img = document.createElement("img");
                    img.className = "map-tile";
                    img.alt = "";
                    img.dataset.key = key;
                    img.src = "https://a.tile.openstreetmap.fr/osmfr/" + zoom + "/" + wrapped + "/" + y + ".png";
                    tiles.appendChild(img);
                }
                img.style.left = x * tileSize - left + "px";
                img.style.top = y * tileSize - top + "px";
            }
        }
        Array.from(tiles.children).forEach(function (img) {
            if (!needed.has(img.dataset.key)) img.remove();
        });
        markers.textContent = "";
        points.forEach(function (point) {
            const link = document.createElement("a");
            link.className = "map-pin map-pin-" + (point.traffic || "none");
            link.href = point.url;
            link.style.left = worldX(point.lon, zoom) - left + "px";
            link.style.top = worldY(point.lat, zoom) - top + "px";
            const precision = point.precision || "";
            link.title = precision ? precision + " · " + point.name : point.name;
            const label = document.createElement("span");
            label.textContent = precision ? precision + " · " + point.name : point.name;
            link.appendChild(label);
            markers.appendChild(link);
        });
    }

    function zoomAt(nextZoom, clientX, clientY) {
        if (nextZoom < 5 || nextZoom > 16 || nextZoom === zoom) return;
        const rect = stage.getBoundingClientRect();
        const px = clientX - rect.left;
        const py = clientY - rect.top;
        const scale = Math.pow(2, nextZoom - zoom);
        const width = stage.clientWidth;
        const height = stage.clientHeight;
        centerX = (centerX - width / 2 + px) * scale - px + width / 2;
        centerY = (centerY - height / 2 + py) * scale - py + height / 2;
        zoom = nextZoom;
        render();
    }

    function zoomFromCenter(step) {
        const rect = stage.getBoundingClientRect();
        zoomAt(zoom + step, rect.left + rect.width / 2, rect.top + rect.height / 2);
    }

    stage.querySelector("[data-map-zoom='in']").addEventListener("click", function () {
        zoomFromCenter(1);
    });
    stage.querySelector("[data-map-zoom='out']").addEventListener("click", function () {
        zoomFromCenter(-1);
    });

    stage.addEventListener("wheel", function (event) {
        event.preventDefault();
        zoomAt(zoom + (event.deltaY > 0 ? -1 : 1), event.clientX, event.clientY);
    }, { passive: false });

    stage.addEventListener("dblclick", function (event) {
        if (event.target.closest(".map-controls") || event.target.closest(".map-pin")) return;
        event.preventDefault();
        zoomAt(zoom + 1, event.clientX, event.clientY);
    });

    let drag = null;
    stage.addEventListener("pointerdown", function (event) {
        if (event.target.closest(".map-controls")) return;
        drag = { x: event.clientX, y: event.clientY, cx: centerX, cy: centerY };
        moved = false;
        stage.classList.add("is-dragging");
        stage.setPointerCapture(event.pointerId);
    });
    stage.addEventListener("pointermove", function (event) {
        if (!drag) return;
        const dx = event.clientX - drag.x;
        const dy = event.clientY - drag.y;
        if (Math.abs(dx) + Math.abs(dy) > 4) moved = true;
        const shift = "translate(" + dx + "px, " + dy + "px)";
        tiles.style.transform = shift;
        markers.style.transform = shift;
    });
    function endDrag(event) {
        if (!drag) return;
        const dx = event.clientX - drag.x;
        const dy = event.clientY - drag.y;
        centerX = drag.cx - dx;
        centerY = drag.cy - dy;
        drag = null;
        stage.classList.remove("is-dragging");
        render();
    }
    stage.addEventListener("pointerup", endDrag);
    stage.addEventListener("pointercancel", endDrag);
    markers.addEventListener("click", function (event) {
        if (moved) {
            event.preventDefault();
            moved = false;
        }
    });

    window.addEventListener("resize", render);
    fit();
})();
