document.addEventListener("DOMContentLoaded", () => {
    const menuButton = document.querySelector(".menu-toggle");
    const navigation = document.querySelector("#primary-nav");

    if (menuButton && navigation) {
        menuButton.addEventListener("click", () => {
            const expanded = menuButton.getAttribute("aria-expanded") === "true";
            menuButton.setAttribute("aria-expanded", String(!expanded));
            navigation.classList.toggle("is-open", !expanded);
        });

        navigation.addEventListener("click", (event) => {
            if (event.target instanceof HTMLAnchorElement) {
                menuButton.setAttribute("aria-expanded", "false");
                navigation.classList.remove("is-open");
            }
        });
    }

    document.querySelectorAll("[data-copy-text]").forEach((button) => {
        if (!(button instanceof HTMLButtonElement)) return;
        button.addEventListener("click", async () => {
            const text = button.getAttribute("data-copy-text") || "";
            let copied = false;
            if (navigator.clipboard && window.isSecureContext) {
                try {
                    await navigator.clipboard.writeText(text);
                    copied = true;
                } catch (_error) {
                    copied = false;
                }
            }
            if (!copied) {
                const temporaryField = document.createElement("textarea");
                temporaryField.value = text;
                temporaryField.setAttribute("readonly", "");
                temporaryField.setAttribute("aria-hidden", "true");
                temporaryField.style.position = "fixed";
                temporaryField.style.left = "-9999px";
                temporaryField.style.opacity = "0";
                document.body.append(temporaryField);
                temporaryField.select();
                try {
                    copied = document.execCommand("copy");
                } catch (_error) {
                    copied = false;
                }
                temporaryField.remove();
            }
            const status = button.parentElement?.querySelector("[data-copy-status]");
            if (status) {
                status.textContent = copied
                    ? "Copied to clipboard."
                    : "Copy failed. Select the message and use your browser's copy command.";
            }
        });
    });

    const signupForm = document.querySelector("[data-validate-passwords]");
    if (signupForm instanceof HTMLFormElement) {
        const password = signupForm.querySelector("#password");
        const confirmation = signupForm.querySelector("#confirm-password");
        if (password instanceof HTMLInputElement && confirmation instanceof HTMLInputElement) {
            const validateMatch = () => {
                confirmation.setCustomValidity(
                    confirmation.value && confirmation.value !== password.value
                        ? "Passwords do not match."
                        : "",
                );
            };
            password.addEventListener("input", validateMatch);
            confirmation.addEventListener("input", validateMatch);
        }
    }

    document.querySelectorAll("[data-ai-form]").forEach((form) => {
        if (!(form instanceof HTMLFormElement)) return;
        form.addEventListener("submit", (event) => {
            const submitter = event.submitter;
            const status = form.querySelector("[data-ai-status]");
            if (status) status.hidden = false;
            form.setAttribute("aria-busy", "true");
            form.querySelectorAll('button[type="submit"]').forEach((button) => {
                if (!(button instanceof HTMLButtonElement)) return;
                button.disabled = true;
            });
            if (submitter instanceof HTMLButtonElement) {
                const loadingLabel = submitter.getAttribute("data-loading-label");
                if (loadingLabel) submitter.textContent = loadingLabel;
            }
        });
    });

    const weatherWidget = document.querySelector("[data-weather-widget]");
    if (weatherWidget) {
        const timeElement = weatherWidget.querySelector("#local-time");
        const locationElement = weatherWidget.querySelector("#current-location");
        const temperatureElement = weatherWidget.querySelector("#weather-temperature");
        const conditionElement = weatherWidget.querySelector("#weather-condition");
        const detailsElement = weatherWidget.querySelector("#weather-details");
        const iconElement = weatherWidget.querySelector("#weather-icon");
        const weatherButton = weatherWidget.querySelector("#enable-weather");
        const profileLocation = weatherWidget.getAttribute("data-profile-location");

        const updateClock = () => {
            if (timeElement) {
                timeElement.textContent = new Intl.DateTimeFormat(undefined, {
                    dateStyle: "medium",
                    timeStyle: "medium",
                }).format(new Date());
            }
        };
        updateClock();
        window.setInterval(updateClock, 1000);

        if (weatherButton instanceof HTMLButtonElement) {
            weatherButton.addEventListener("click", () => {
                if (!navigator.geolocation) {
                    if (detailsElement) detailsElement.textContent = "This browser does not support location access.";
                    return;
                }

                weatherButton.disabled = true;
                if (detailsElement) detailsElement.textContent = "Waiting for your location permission…";
                navigator.geolocation.getCurrentPosition(async (position) => {
                    const { latitude, longitude } = position.coords;
                    if (locationElement) {
                        locationElement.textContent = `Your current location · ${latitude.toFixed(2)}, ${longitude.toFixed(2)}`;
                    }
                    if (detailsElement) detailsElement.textContent = "Getting the local forecast…";

                    try {
                        const query = new URLSearchParams({
                            latitude: String(latitude),
                            longitude: String(longitude),
                            current: "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
                            timezone: "auto",
                        });
                        const response = await fetch(`https://api.open-meteo.com/v1/forecast?${query}`);
                        if (!response.ok) throw new Error("Weather service is unavailable.");
                        const forecast = await response.json();
                        const current = forecast.current;
                        if (!current) throw new Error("The weather service returned no current conditions.");

                        const weatherDescriptions = {
                            0: ["Clear skies", "☀"],
                            1: ["Mostly clear", "🌤"],
                            2: ["Partly cloudy", "⛅"],
                            3: ["Overcast", "☁"],
                            45: ["Foggy", "🌫"],
                            48: ["Icy fog", "🌫"],
                            51: ["Light drizzle", "🌦"],
                            53: ["Drizzle", "🌦"],
                            55: ["Heavy drizzle", "🌧"],
                            61: ["Light rain", "🌦"],
                            63: ["Rain", "🌧"],
                            65: ["Heavy rain", "🌧"],
                            71: ["Light snow", "🌨"],
                            73: ["Snow", "🌨"],
                            75: ["Heavy snow", "❄"],
                            80: ["Rain showers", "🌦"],
                            81: ["Rain showers", "🌧"],
                            82: ["Heavy showers", "⛈"],
                            95: ["Thunderstorm", "⛈"],
                            96: ["Thunderstorm with hail", "⛈"],
                            99: ["Severe thunderstorm", "⛈"],
                        };
                        const [description, icon] = weatherDescriptions[current.weather_code] || ["Conditions updated", "☁"];
                        if (temperatureElement) temperatureElement.textContent = `${Math.round(current.temperature_2m)}°`;
                        if (conditionElement) conditionElement.textContent = description;
                        if (iconElement) iconElement.textContent = icon;
                        if (detailsElement) {
                            detailsElement.textContent = `Feels like ${Math.round(current.apparent_temperature)}° · Wind ${Math.round(current.wind_speed_10m)} km/h`;
                        }
                        if (forecast.timezone && timeElement) {
                            timeElement.textContent = new Intl.DateTimeFormat(undefined, {
                                dateStyle: "medium",
                                timeStyle: "medium",
                                timeZone: forecast.timezone,
                            }).format(new Date());
                        }
                        weatherButton.textContent = "Refresh weather";
                    } catch (error) {
                        if (detailsElement) detailsElement.textContent = error instanceof Error ? error.message : "Could not load weather.";
                    } finally {
                        weatherButton.disabled = false;
                    }
                }, (error) => {
                    if (detailsElement) {
                        detailsElement.textContent = error.code === error.PERMISSION_DENIED
                            ? "Location permission was not granted. You can try again in your browser settings."
                            : "Could not get your location. Please try again.";
                    }
                    weatherButton.disabled = false;
                    if (locationElement && profileLocation) locationElement.textContent = profileLocation;
                }, { enableHighAccuracy: false, maximumAge: 300000, timeout: 10000 });
            });
        }
    }

    document.querySelectorAll("[data-file-name]").forEach((input) => {
        if (!(input instanceof HTMLInputElement)) return;
        input.addEventListener("change", () => {
            const form = input.closest("form");
            const label = form && form.querySelector("[data-file-label]");
            if (label) label.textContent = input.files && input.files[0] ? input.files[0].name : "";

            const previousPreview = form && form.querySelector(".upload-preview");
            if (previousPreview) previousPreview.remove();
            const file = input.files && input.files[0];
            if (form && file && file.type.startsWith("image/")) {
                const preview = document.createElement("img");
                preview.className = "upload-preview";
                preview.src = URL.createObjectURL(file);
                preview.alt = "Selected image preview";
                input.insertAdjacentElement("afterend", preview);
            }
        });
    });

    document.querySelectorAll("[data-enter-to-send]").forEach((field) => {
        if (!(field instanceof HTMLTextAreaElement)) return;
        field.addEventListener("keydown", (event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
                event.preventDefault();
                field.form?.requestSubmit();
            }
        });
    });

    const transcript = document.querySelector("#chat-transcript");
    if (transcript) transcript.scrollTop = transcript.scrollHeight;

    const studyPage = document.querySelector("[data-study-lesson]");
    if (studyPage) {
        const focusToggle = studyPage.querySelector("[data-focus-toggle]");
        const focusExit = studyPage.querySelector("[data-focus-exit]");
        const setFocusMode = (enabled) => {
            document.body.classList.toggle("is-study-focus", enabled);
            studyPage.classList.toggle("is-focus-mode", enabled);
            if (focusToggle) focusToggle.setAttribute("aria-pressed", String(enabled));
        };
        if (focusToggle) focusToggle.addEventListener("click", () => setFocusMode(true));
        if (focusExit) focusExit.addEventListener("click", () => setFocusMode(false));
        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && document.body.classList.contains("is-study-focus")) {
                setFocusMode(false);
            }
        });

        const timer = studyPage.querySelector("[data-focus-timer]");
        if (timer) {
            const duration = Number(timer.getAttribute("data-duration"));
            const elapsed = Number(timer.getAttribute("data-elapsed"));
            const display = timer.querySelector("[data-timer-display]");
            const progress = timer.querySelector("[data-timer-progress]");
            const status = timer.querySelector("[data-timer-status]");
            const isRunning = status && status.textContent.trim() !== "Session paused";
            if (display && Number.isFinite(duration) && Number.isFinite(elapsed)) {
                const endAt = Date.now() + Math.max(0, duration - elapsed) * 1000;
                let finishSubmitted = false;
                const updateTimer = () => {
                    const remaining = isRunning ? Math.max(0, Math.ceil((endAt - Date.now()) / 1000)) : Math.max(0, duration - elapsed);
                    const minutes = Math.floor(remaining / 60).toString().padStart(2, "0");
                    const seconds = (remaining % 60).toString().padStart(2, "0");
                    display.textContent = `${minutes}:${seconds}`;
                    if (progress) progress.value = duration - remaining;
                    if (remaining === 0 && isRunning && !finishSubmitted) {
                        finishSubmitted = true;
                        if (status) status.textContent = "Focus goal reached";
                        const endButton = timer.closest(".study-focus-card")?.querySelector('button[name="action"][value="end"]');
                        if (endButton instanceof HTMLButtonElement) window.setTimeout(() => endButton.form?.requestSubmit(endButton), 1200);
                    }
                };
                updateTimer();
                if (isRunning) window.setInterval(updateTimer, 1000);
            }
        }

        const voiceStatus = studyPage.querySelector("[data-voice-status]");
        const settingBoxes = studyPage.querySelectorAll("[data-voice-setting]");
        const storageKeys = { input: "ebusua-study-voice-input", output: "ebusua-study-voice-output" };
        const voiceEnabled = { input: false, output: false };
        const readVoiceSetting = (key) => {
            try {
                return window.localStorage.getItem(key) === "true";
            } catch (_error) {
                if (voiceStatus) voiceStatus.textContent = "This browser does not allow saving voice preferences. You can still enable them for this page.";
                return false;
            }
        };
        const saveVoiceSetting = (key, enabled) => {
            try {
                window.localStorage.setItem(key, String(enabled));
            } catch (_error) {
                if (voiceStatus) voiceStatus.textContent = "This browser could not save your voice preference. It will apply for this page only.";
            }
        };
        settingBoxes.forEach((setting) => {
            if (!(setting instanceof HTMLInputElement)) return;
            const kind = setting.getAttribute("data-voice-setting");
            if (kind !== "input" && kind !== "output") return;
            setting.checked = readVoiceSetting(storageKeys[kind]);
            voiceEnabled[kind] = setting.checked;
            setting.addEventListener("change", () => {
                voiceEnabled[kind] = setting.checked;
                saveVoiceSetting(storageKeys[kind], setting.checked);
                if (voiceStatus) {
                    voiceStatus.textContent = setting.checked
                        ? `${kind === "input" ? "Voice input" : "Spoken answers"} enabled on this device.`
                        : `${kind === "input" ? "Voice input" : "Spoken answers"} disabled.`;
                }
            });
        });

        const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
        const voiceButton = studyPage.querySelector("[data-voice-input]");
        if (voiceButton instanceof HTMLButtonElement) {
            if (!SpeechRecognition) {
                voiceButton.disabled = true;
                if (voiceStatus) voiceStatus.textContent = "Voice input is not supported by this browser. You can still type questions.";
            } else {
                voiceButton.addEventListener("click", () => {
                    if (!voiceEnabled.input) {
                        if (voiceStatus) voiceStatus.textContent = "Enable voice input first. The browser will ask for microphone permission when you choose Speak.";
                        return;
                    }
                    const recognition = new SpeechRecognition();
                    recognition.lang = studyPage.getAttribute("data-study-subject") === "french" ? "fr-FR" : "en-US";
                    recognition.interimResults = false;
                    recognition.maxAlternatives = 1;
                    recognition.onresult = (event) => {
                        const question = studyPage.querySelector("[data-study-question]");
                        if (question instanceof HTMLTextAreaElement) {
                            question.value = `${question.value}${question.value ? " " : ""}${event.results[0][0].transcript}`;
                            question.focus();
                        }
                        if (voiceStatus) voiceStatus.textContent = "Voice captured. Review your question, then choose Ask Mr. GREEN to send it.";
                    };
                    recognition.onerror = (event) => {
                        if (voiceStatus) voiceStatus.textContent = event.error === "not-allowed"
                            ? "Microphone permission was not granted. You can allow it in browser settings or type your question."
                            : `Voice input could not start (${event.error}). You can type your question instead.`;
                    };
                    recognition.onstart = () => {
                        if (voiceStatus) voiceStatus.textContent = "Listening now. Speak your question; nothing is sent until you submit it.";
                    };
                    try {
                        recognition.start();
                    } catch (_error) {
                        if (voiceStatus) voiceStatus.textContent = "Voice input could not start. Check microphone permission or type your question instead.";
                    }
                });
            }
        }

        studyPage.querySelectorAll("[data-speak]").forEach((button) => {
            if (!(button instanceof HTMLButtonElement)) return;
            if (!("speechSynthesis" in window) || !("SpeechSynthesisUtterance" in window)) {
                button.disabled = true;
                return;
            }
            button.addEventListener("click", () => {
                if (!voiceEnabled.output) {
                    if (voiceStatus) voiceStatus.textContent = "Enable spoken answers first, then choose Read aloud.";
                    return;
                }
                if (window.speechSynthesis.paused) {
                    window.speechSynthesis.resume();
                    button.textContent = "⏸ Pause";
                    return;
                }
                if (window.speechSynthesis.speaking) {
                    window.speechSynthesis.pause();
                    button.textContent = "▶ Resume";
                    return;
                }
                const utterance = new SpeechSynthesisUtterance(button.getAttribute("data-speak") || "");
                utterance.lang = studyPage.getAttribute("data-study-subject") === "french" ? "fr-FR" : "en-US";
                utterance.onend = () => {
                    button.textContent = "▶ Read aloud";
                    button.setAttribute("aria-pressed", "false");
                };
                utterance.onerror = () => {
                    button.textContent = "▶ Read aloud";
                    button.setAttribute("aria-pressed", "false");
                    if (voiceStatus) voiceStatus.textContent = "Audio playback could not start. Try another browser or read the lesson text.";
                };
                window.speechSynthesis.speak(utterance);
                button.textContent = "⏸ Pause";
                button.setAttribute("aria-pressed", "true");
            });
        });
        window.addEventListener("pagehide", () => {
            if ("speechSynthesis" in window) window.speechSynthesis.cancel();
        });
    }
});
