"use strict";

let stationsData = [];
let isLoading = false;

const searchInput = document.getElementById("search");
const listContainer = document.getElementById("stations-list");
const statusMessage = document.getElementById("status-message");
const errorBanner = document.getElementById("error-banner");
const errorText = document.getElementById("error-text");
const retryButton = document.getElementById("retry-button");

function isValidCoordinatePair(latitude, longitude) {
    return (
        typeof latitude === "number" &&
        typeof longitude === "number" &&
        Number.isFinite(latitude) &&
        Number.isFinite(longitude) &&
        latitude >= -90 &&
        latitude <= 90 &&
        longitude >= -180 &&
        longitude <= 180
    );
}

function buildMapsUrl(latitude, longitude) {
    const url = new URL("https://www.google.com/maps/search/");
    url.searchParams.set("api", "1");
    url.searchParams.set("query", `${latitude},${longitude}`);
    return url.toString();
}

function setStatus(message) {
    if (statusMessage) {
        statusMessage.textContent = message;
    }
}

function showError(message) {
    if (!errorBanner || !errorText) {
        return;
    }
    errorText.textContent = message;
    errorBanner.hidden = false;
}

function hideError() {
    if (!errorBanner || !errorText) {
        return;
    }
    errorBanner.hidden = true;
    errorText.textContent = "";
}

function createStationCard(station) {
    const item = document.createElement("li");
    item.className = "station-card";

    const infoDiv = document.createElement("div");
    infoDiv.className = "station-info";

    const heading = document.createElement("h2");
    const stationNumber = Number.isInteger(station.station_number)
        ? String(station.station_number)
        : "Unknown";
    heading.textContent = `LS ${stationNumber}`;

    const namePara = document.createElement("p");
    const stationName =
        typeof station.station_name === "string" && station.station_name.trim() !== ""
            ? station.station_name
            : "Unnamed station";
    namePara.textContent = stationName;

    infoDiv.appendChild(heading);
    infoDiv.appendChild(namePara);

    const actionDiv = document.createElement("div");
    if (isValidCoordinatePair(station.latitude, station.longitude)) {
        const link = document.createElement("a");
        link.className = "nav-btn";
        link.href = buildMapsUrl(station.latitude, station.longitude);
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.setAttribute(
            "aria-label",
            `Open Google Maps route for LS ${stationNumber}: ${stationName}`
        );
        link.textContent = "ROUTE";
        actionDiv.appendChild(link);
    } else {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "nav-btn no-gps";
        button.disabled = true;
        button.textContent = "NO GPS";
        actionDiv.appendChild(button);
    }

    item.appendChild(infoDiv);
    item.appendChild(actionDiv);
    return item;
}

function renderStations(data) {
    if (!listContainer) {
        return;
    }

    if (!Array.isArray(data) || data.length === 0) {
        const emptyItem = document.createElement("li");
        emptyItem.className = "empty-state";
        emptyItem.textContent = "No stations matched your search.";
        listContainer.replaceChildren(emptyItem);
        setStatus("Showing 0 stations.");
        return;
    }

    const fragment = document.createDocumentFragment();
    for (const station of data) {
        fragment.appendChild(createStationCard(station));
    }
    listContainer.replaceChildren(fragment);

    const total = stationsData.length;
    const shown = data.length;
    setStatus(
        shown === total
            ? `Showing ${shown} station${shown === 1 ? "" : "s"}.`
            : `Showing ${shown} of ${total} stations.`
    );
}

function applyFilter() {
    if (!searchInput) {
        renderStations(stationsData);
        return;
    }
    const query = searchInput.value.trim().toLowerCase();
    if (!query) {
        renderStations(stationsData);
        return;
    }
    const filtered = stationsData.filter((station) => {
        const numMatch =
            station.station_number !== null &&
            station.station_number !== undefined &&
            String(station.station_number).toLowerCase().includes(query);
        const nameMatch =
            typeof station.station_name === "string" &&
            station.station_name.toLowerCase().includes(query);
        return numMatch || nameMatch;
    });
    renderStations(filtered);
}

async function fetchStations() {
    if (isLoading) {
        return;
    }
    isLoading = true;
    hideError();
    setStatus("Loading stations...");
    if (retryButton) {
        retryButton.disabled = true;
    }

    try {
        const response = await fetch("/api/stations", {
            headers: { Accept: "application/json" },
            cache: "no-store",
        });
        if (!response.ok) {
            throw new Error(`HTTP ${response.status}`);
        }
        const payload = await response.json();
        if (!Array.isArray(payload)) {
            throw new Error("Unexpected response payload");
        }
        stationsData = payload;
        applyFilter();
    } catch (error) {
        console.error("Failed to fetch stations:", error);
        stationsData = [];
        if (listContainer) {
            listContainer.replaceChildren();
        }
        setStatus("Station data is currently unavailable.");
        showError("Unable to connect to the station API. Please try again.");
    } finally {
        isLoading = false;
        if (retryButton) {
            retryButton.disabled = false;
        }
    }
}

if (searchInput) {
    searchInput.addEventListener("input", applyFilter);
}

if (retryButton) {
    retryButton.addEventListener("click", fetchStations);
}

fetchStations();
