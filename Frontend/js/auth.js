(() => {
  "use strict";

  // All authentication, OTP, and PostgreSQL sessions use HttpOnly cookies via FastAPI.
  const API_BASE =
    window.BEEVOLVE_API_BASE ||
    (!window.location.hostname || ["127.0.0.1", "localhost"].includes(window.location.hostname)
      ? `http://${window.location.hostname || "127.0.0.1"}:8000`
      : window.location.origin);

  const $ = (id) => document.getElementById(id);

  const messageBox = $("auth-message");
  const messageCopy = messageBox?.querySelector(".toast-copy");
  const dismissButton = messageBox?.querySelector(".toast-dismiss");

  let messageTimer;


  // ============================================================
  // MESSAGE
  // ============================================================

  function showMessage(message, type = "info") {

    if (!messageBox) return;

    window.clearTimeout(messageTimer);

    if (!message) {
      messageBox.hidden = true;
      return;
    }

    if (messageCopy) {
      messageCopy.textContent = message;
    }

    messageBox.className = `auth-message ${type}`;

    messageBox.setAttribute(
      "role",
      type === "error" ? "alert" : "status"
    );

    messageBox.hidden = false;

    messageTimer = window.setTimeout(() => {
      messageBox.hidden = true;
    }, type === "success" ? 7000 : 5000);
  }


  dismissButton?.addEventListener("click", () => {

    window.clearTimeout(messageTimer);

    messageBox.hidden = true;

  });


  // ============================================================
  // LOADING
  // ============================================================

  function setLoading(form, loading, loadingText) {

    const button = form?.querySelector(".btn-primary");

    if (!button) return;

    if (loading) {

      button.dataset.originalText = button.innerHTML;

      button.innerHTML = loadingText;

      button.disabled = true;

    } else {

      button.innerHTML =
        button.dataset.originalText || button.innerHTML;

      delete button.dataset.originalText;
      updateSubmitButtons();

    }
  }


  // ============================================================
  // MOBILE NORMALIZATION
  // ============================================================

 
function normalizeMobile(value) {
  let cleaned = String(value || "")
    .replace(/[^\d+]/g, "")
    .trim();

  if (cleaned.startsWith("+91")) {
    cleaned = cleaned.slice(3);
  } else if (cleaned.startsWith("0091")) {
    cleaned = cleaned.slice(4);
  } else if (cleaned.startsWith("91") && cleaned.length === 12) {
    cleaned = cleaned.slice(2);
  }

  cleaned = cleaned.replace(/\D/g, "");

  // Do not silently remove extra digits.
  if (!/^[6-9]\d{9}$/.test(cleaned)) {
    return "";
  }

  return "+91" + cleaned;
}


  // ============================================================
  // PASSWORD VALIDATION
  // ============================================================

  function validatePassword(password) {

    if (password.length < 8) {
      return "Use at least 8 characters.";
    }

    if (!/[A-Za-z]/.test(password)) {
      return "Include at least one letter.";
    }

    if (!/[0-9]/.test(password)) {
      return "Include at least one number.";
    }

    if (!/[^A-Za-z0-9]/.test(password)) {
      return "Include at least one symbol.";
    }

    return "";
  }

  function updateSubmitButtons() {
    const loginEmail = $("login-email");
    const loginPassword = $("login-pass");
    const loginButton = loginForm?.querySelector(".btn-primary");
    if (loginButton && !loginButton.dataset.originalText) {
      loginButton.disabled = !(
        loginEmail?.value.trim() &&
        loginEmail.checkValidity() &&
        loginPassword?.value
      );
    }

    const name = $("reg-name");
    const mobile = $("reg-mobile");
    const email = $("reg-email");
    const password = $("reg-pass");
    const confirmation = $("reg-confirm-pass");
    const terms = registerForm?.querySelector('input[type="checkbox"]');
    const registerButton = registerForm?.querySelector(".btn-primary");
    if (registerButton && !registerButton.dataset.originalText) {
      registerButton.disabled = !(
        name?.value.trim().length >= 2 &&
        email?.value.trim() &&
        email.checkValidity() &&
        normalizeMobile(mobile?.value) &&
        password?.value &&
        !validatePassword(password.value) &&
        confirmation?.value &&
        confirmation.value === password.value &&
        terms?.checked
      );
    }
  }


  // ============================================================
  // FRIENDLY ERRORS
  // ============================================================

  function friendlyError(error) {

    const msg = String(
      error?.message || error || ""
    ).toLowerCase();


    if (
      msg.includes("already exists") ||
      msg.includes("already registered")
    ) {
      return "An account with this email already exists. Please sign in.";
    }


    if (
      msg.includes("invalid login credentials")
    ) {
      return "Incorrect email or password.";
    }


    if (
      msg.includes("email not confirmed")
    ) {
      return "Please verify your email before signing in.";
    }


    if (
      msg.includes("rate limit")
    ) {
      return "Too many attempts. Please wait and try again.";
    }


    if (
      msg.includes("failed to fetch")
    ) {
      return "Unable to connect to the backend. Make sure FastAPI is running.";
    }


    return (
      error?.message ||
      "Something went wrong. Please try again."
    );
  }


  // ============================================================
  // API HELPER
  // ============================================================

  async function api(path, options = {}) {

    const response = await fetch(
      `${API_BASE}${path}`,
      {
        credentials: "include",

        ...options,

        headers: {

          ...(options.body
            ? {
                "Content-Type":
                  "application/json"
              }
            : {}),

          ...(options.headers || {})
        }
      }
    );


    let body = {};

    try {

      body = await response.json();

    } catch (_) {}


    if (!response.ok) {

      const err = new Error(
        typeof body.detail === "string"
          ? body.detail
          : "Request failed."
      );

      err.status = response.status;

      throw err;
    }


    return body;
  }


  // ============================================================
  // TABS / UI
  // ============================================================

  const tabs = $("tabs");

  const tabBtns =
    tabs
      ? tabs.querySelectorAll(".tab-btn")
      : [];

  const panelLogin = $("panel-login");
  const panelRegister = $("panel-register");
  const panelVerify = $("panel-verify");

  const loginForm = $("login-form");
  const registerForm = $("register-form");


  function setMode(mode) {

    const isRegister =
      mode === "register";


    if (tabs) {

      tabs.style.display = "";

      tabs.classList.toggle(
        "mode-register",
        isRegister
      );
    }


    tabBtns.forEach((button) => {

      button.classList.toggle(
        "active",
        button.dataset.tab === mode
      );

    });


    if (panelLogin) {

      panelLogin.style.display =
        isRegister
          ? "none"
          : "block";
    }


    if (panelRegister) {

      panelRegister.style.display =
        isRegister
          ? "block"
          : "none";
    }


    if (panelVerify) {

      panelVerify.style.display =
        "none";
    }


    if (loginForm) {

      loginForm.classList.toggle(
        "active",
        !isRegister
      );
    }


    if (registerForm) {

      registerForm.classList.toggle(
        "active",
        isRegister
      );
    }


    showMessage("");
    updateSubmitButtons();
  }


  // ============================================================
  // EMAIL OTP VERIFICATION (DIRECT FLOW)
  // ============================================================

  const verifyOtpForm = $("verify-otp-form");
  const verifyOtpInput = $("email-otp-code");
  const verifyOtpBtn = $("verify-email-otp-btn");
  const verifyEmailDisplay = $("verify-email-display");
  const verifyResendBtn = $("verify-resend");
  const verifyBackLogin = $("verify-back-login");

  let pendingSignup = {
    userId: null,
    email: null,
    mobile: null
  };
  let resendTimerId = null;

  function startResendCooldown(seconds = 60) {
    if (!verifyResendBtn) return;
    window.clearInterval(resendTimerId);
    let remaining = seconds;
    verifyResendBtn.disabled = true;
    verifyResendBtn.textContent = `Resend code in ${remaining}s`;

    resendTimerId = window.setInterval(() => {
      remaining -= 1;
      if (remaining <= 0) {
        window.clearInterval(resendTimerId);
        verifyResendBtn.disabled = false;
        verifyResendBtn.textContent = "Resend code";
        return;
      }
      verifyResendBtn.textContent = `Resend code in ${remaining}s`;
    }, 1000);
  }

  function showVerifyPanel({ userId, email, mobile, cooldownSeconds = 0 }) {
    pendingSignup = { userId, email, mobile };

    if (tabs) tabs.style.display = "none";
    if (panelLogin) panelLogin.style.display = "none";
    if (panelRegister) panelRegister.style.display = "none";
    if (panelVerify) panelVerify.style.display = "block";
    if (verifyEmailDisplay) verifyEmailDisplay.textContent = email || "your email";

    if (verifyOtpInput) {
      verifyOtpInput.value = "";
      verifyOtpInput.focus();
    }

    if (cooldownSeconds > 0) {
      startResendCooldown(cooldownSeconds);
    } else if (verifyResendBtn) {
      window.clearInterval(resendTimerId);
      verifyResendBtn.disabled = false;
      verifyResendBtn.textContent = "Resend code";
    }
  }

  async function sendEmailOtp({ silent = false } = {}) {
    if (!pendingSignup.email || !pendingSignup.userId) {
      showMessage("Something went wrong. Please create your account again.", "error");
      return false;
    }

    if (verifyResendBtn) {
      verifyResendBtn.disabled = true;
      verifyResendBtn.textContent = "Sending code…";
    }

    try {
      await api("/api/auth/email-otp/send", {
        method: "POST",
        body: JSON.stringify({
          email: pendingSignup.email,
          user_id: pendingSignup.userId
        })
      });

      startResendCooldown(60);

      if (!silent) {
        showMessage(
          `A 6-character verification code has been sent to ${pendingSignup.email}.`,
          "success"
        );
      }

      verifyOtpInput?.focus();
      return true;
    } catch (error) {
      if (verifyResendBtn) {
        verifyResendBtn.disabled = false;
        verifyResendBtn.textContent = "Resend code";
      }
      showMessage(friendlyError(error), "error");
      return false;
    }
  }

  verifyOtpInput?.addEventListener("input", (event) => {
    event.target.value = event.target.value
      .replace(/[^a-zA-Z0-9]/g, "")
      .toUpperCase()
      .slice(0, 6);
  });

  async function verifyEmailOtp() {
    const code = verifyOtpInput?.value.trim().toUpperCase();

    if (!code) {
      showMessage("Please enter the verification code.", "error");
      verifyOtpInput?.focus();
      return;
    }

    if (!/^[A-Z0-9]{6}$/.test(code)) {
      showMessage("Please enter the 6-character verification code.", "error");
      verifyOtpInput?.focus();
      return;
    }

    if (!pendingSignup.email || !pendingSignup.userId) {
      showMessage("Something went wrong. Please create your account again.", "error");
      return;
    }

    const originalHtml = verifyOtpBtn?.innerHTML;
    try {
      if (verifyOtpBtn) {
        verifyOtpBtn.disabled = true;
        verifyOtpBtn.textContent = "Verifying & signing in…";
      }

      const result = await api("/api/auth/email-otp/verify", {
        method: "POST",
        body: JSON.stringify({
          email: pendingSignup.email,
          user_id: pendingSignup.userId,
          code
        })
      });

      window.clearInterval(resendTimerId);
      showMessage(result.message || "Email verified! Signing you in…", "success");

      setTimeout(() => {
        if (result.authenticated) {
          window.location.href = "dashboard.html";
          return;
        }
        setMode("login");
        if ($("login-email")) {
          $("login-email").value = pendingSignup.email;
        }
      }, 450);
    } catch (error) {
      showMessage(friendlyError(error), "error");
    } finally {
      if (verifyOtpBtn) {
        verifyOtpBtn.disabled = false;
        if (originalHtml) verifyOtpBtn.innerHTML = originalHtml;
      }
    }
  }

  verifyOtpForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    await verifyEmailOtp();
  });

  verifyResendBtn?.addEventListener("click", async () => {
    await sendEmailOtp();
  });

  verifyBackLogin?.addEventListener("click", (event) => {
    event.preventDefault();
    window.clearInterval(resendTimerId);
    setMode("login");
  });


  // ============================================================
  // INITIAL UI
  // ============================================================

  if (panelRegister) {

    panelRegister.style.display =
      "none";
  }


  tabBtns.forEach((button) => {

    button.addEventListener(
      "click",
      () => {

        setMode(
          button.dataset.tab
        );

      }
    );

  });


  document
    .querySelectorAll("[data-switch]")
    .forEach((element) => {

      element.addEventListener(
        "click",
        (event) => {

          event.preventDefault();

          setMode(
            element.dataset.switch
          );

        }
      );

    });


  // ============================================================
  // PASSWORD VISIBILITY
  // ============================================================

  document
    .querySelectorAll(".toggle-visibility")
    .forEach((button) => {

      button.addEventListener(
        "click",
        () => {

          const input =
            button.previousElementSibling;

          if (!input) return;


          const showing =
            input.type === "text";


          input.type =
            showing
              ? "password"
              : "text";


          button.setAttribute(
            "aria-label",
            showing
              ? "Show password"
              : "Hide password"
          );


          const svg =
            button.querySelector("svg");


          if (svg) {

            svg.innerHTML =
              showing

                ? '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>'

                : '<path d="M3 3l18 18"/><path d="M10.6 5.1A9.9 9.9 0 0 1 12 5c6.4 0 10 7 10 7a17.6 17.6 0 0 1-3.4 4.4M6.7 6.7C4 8.4 2 12 2 12s3.6 7 10 7c1.4 0 2.6-.3 3.7-.8M9.9 9.9a3 3 0 0 0 4.2 4.2"/>';

          }

        }
      );

    });


  // ============================================================
  // PASSWORD STRENGTH
  // ============================================================

  const regPass =
    $("reg-pass");

  const confirmPass =
    $("reg-confirm-pass");

  const meterBars =
    document.querySelectorAll(
      ".password-meter i"
    );

  const meterColors = [
    "#d9704f",
    "#e8a33d",
    "#e8a33d",
    "#7ea678"
  ];


  function updateConfirmHint() {

    const hint =
      $("confirm-password-hint");


    if (
      !hint ||
      !confirmPass ||
      !regPass
    ) {
      return;
    }


    if (!confirmPass.value) {

      hint.textContent = "";

      hint.className =
        "hint";

      return;
    }


    if (
      confirmPass.value ===
      regPass.value
    ) {

      hint.textContent =
        "Passwords match.";

      hint.className =
        "hint success";

    } else {

      hint.textContent =
        "Passwords do not match.";

      hint.className =
        "hint error";

    }
  }


  regPass?.addEventListener(
    "input",
    () => {

      const value =
        regPass.value;

      let score = 0;


      if (value.length >= 8) {
        score++;
      }


      if (/[0-9]/.test(value)) {
        score++;
      }


      if (/[^A-Za-z0-9]/.test(value)) {
        score++;
      }


      if (
        /[A-Z]/.test(value) &&
        /[a-z]/.test(value)
      ) {
        score++;
      }


      meterBars.forEach(
        (bar, i) => {

          bar.style.background =
            i < score
              ? meterColors[score - 1]
              : "var(--border)";

        }
      );


      updateConfirmHint();

    }
  );


  confirmPass?.addEventListener(
    "input",
    () => {
      updateConfirmHint();
      updateSubmitButtons();
    }
  );

  [
    "login-email",
    "login-pass",
    "reg-name",
    "reg-mobile",
    "reg-email",
    "reg-pass",
    "reg-confirm-pass"
  ].forEach((id) => {
    $(id)?.addEventListener("input", updateSubmitButtons);
    $(id)?.addEventListener("change", updateSubmitButtons);
  });
  registerForm?.querySelector('input[type="checkbox"]')
    ?.addEventListener("change", updateSubmitButtons);
  updateSubmitButtons();


  // ============================================================
  // REGISTRATION
  // ============================================================

  registerForm?.addEventListener(
    "submit",
    async (e) => {

      e.preventDefault();

      showMessage("");


      const name =
        $("reg-name")
          ?.value
          .trim();


      const email =
        $("reg-email")
          ?.value
          .trim()
          .toLowerCase();


      const mobile =
        normalizeMobile(
          $("reg-mobile")
            ?.value || ""
        );

      if (!mobile) {
  return showMessage(
    "Please enter a valid 10-digit Indian mobile number.",
    "error"
  );
}  


      const password =
        $("reg-pass")
          ?.value || "";


      const confirm =
        $("reg-confirm-pass")
          ?.value || "";


      const terms = registerForm.querySelector(
      'input[type="checkbox"]'
      )?.checked;


      // --------------------------------------------------------
      // Validation
      // --------------------------------------------------------

      if (
        !name ||
        name.length < 2
      ) {

        return showMessage(
          "Please enter your full name.",
          "error"
        );
      }


      if (
        !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(
          email
        )
      ) {

        return showMessage(
          "Please enter a valid email address.",
          "error"
        );
      }


      if (
        mobile.replace(
          /\D/g,
          ""
        ).length < 10
      ) {

        return showMessage(
          "Please enter a valid mobile number.",
          "error"
        );
      }


      const passwordError =
        validatePassword(password);


      if (passwordError) {

        return showMessage(
          passwordError,
          "error"
        );
      }


      if (
        password !== confirm
      ) {

        return showMessage(
          "Passwords do not match.",
          "error"
        );
      }


      if (!terms) {
      return showMessage(
      "Please accept the terms and privacy policy.",
      "error"
        );
      }

      // --------------------------------------------------------
      // Create account
      // --------------------------------------------------------

      setLoading(
        registerForm,
        true,
        "Creating account & sending OTP…"
      );

      try {
        const result = await api("/api/auth/register", {
          method: "POST",
          body: JSON.stringify({
            name,
            email,
            mobile,
            password,
            confirm_password: confirm,
            terms_accepted: true
          })
        });

        // Automatically fill the registered email
        // in case user returns to Login.
        if ($("login-email")) {
          $("login-email").value = email;
          updateSubmitButtons();
        }

        pendingSignup = {
          userId: result.user_id,
          email,
          mobile
        };

        // Immediately send OTP and transition straight to OTP entry screen.
        const sent = await sendEmailOtp({ silent: true });
        showVerifyPanel({
          userId: result.user_id,
          email,
          mobile,
          cooldownSeconds: sent ? 60 : 0
        });

        if (sent) {
          showMessage(
            `Account created! A 6-character code has been sent to ${email}.`,
            "success"
          );
        }


      } catch (error) {

        const errorMessage =
          String(
            error?.message || ""
          ).toLowerCase();


        const accountExists =
          error?.status === 409 ||
          errorMessage.includes(
            "already exists"
          ) ||
          errorMessage.includes(
            "already registered"
          );


        if (accountExists) {

          setMode("login");


          if ($("login-email")) {

            $("login-email").value =
              email;
          }


          showMessage(
            "This account already exists. Please log in.",
            "info"
          );


        } else {

          showMessage(
            friendlyError(error),
            "error"
          );

        }


      } finally {

        setLoading(
          registerForm,
          false
        );

      }

    }
  );


  // ============================================================
  // LOGIN
  // ============================================================

  loginForm?.addEventListener(
    "submit",
    async (e) => {

      e.preventDefault();

      showMessage("");


      const email =
        $("login-email")
          ?.value
          .trim()
          .toLowerCase();


      const password =
        $("login-pass")
          ?.value || "";


      if (
        !email ||
        !password
      ) {

        return showMessage(
          "Enter your email and password.",
          "error"
        );
      }


      setLoading(
        loginForm,
        true,
        "Signing in…"
      );


      try {

        await api(
          "/api/auth/login",
          {

            method: "POST",

            body: JSON.stringify({
              email,
              password
            })

          }
        );


        showMessage(
          "Signed in successfully. Redirecting…",
          "success"
        );


        window.location.href =
          "dashboard.html";


      } catch (error) {

        showMessage(
          friendlyError(error),
          "error"
        );


      } finally {

        setLoading(
          loginForm,
          false
        );

      }

    }
  );


  // ============================================================
  // FORGOT PASSWORD
  // ============================================================

  let forgotInFlight = false;
  $("forgot-password")
    ?.addEventListener(
      "click",
      async (e) => {
        e.preventDefault();
        if (forgotInFlight) return;

        const email =
          $("login-email")
            ?.value
            .trim()
            .toLowerCase();

        if (!email) {
          $("login-email")?.focus();
          return showMessage(
            "Enter your email first, then click Forgot password.",
            "error"
          );
        }

        forgotInFlight = true;
        try {
          const result =
            await api(
              "/api/auth/forgot-password",
              {
                method: "POST",
                body: JSON.stringify({
                  email
                })
              }
            );

          showMessage(
            result.message,
            "success"
          );
        } catch (error) {
          showMessage(
            friendlyError(error),
            "error"
          );
        } finally {
          forgotInFlight = false;
        }
      }
    );


  // ============================================================
  // OAUTH
  // ============================================================

  async function startOAuth(
    provider
  ) {

    try {

      const result =
        await api(
          `/api/auth/oauth/${provider}`
        );


      window.location.href =
        result.url;


    } catch (error) {

      showMessage(
        friendlyError(error),
        "error"
      );

    }
  }


  // Google
  document
    .querySelectorAll(".social-google")
    .forEach((button) => {

      button.addEventListener(
        "click",
        (e) => {

          e.preventDefault();

          startOAuth("google");

        }
      );

    });


  // ============================================================
  // TERMS / PRIVACY
  // ============================================================

  document
    .querySelectorAll(
      ".check .link-amber"
    )
    .forEach((link) => {

      link.addEventListener(
        "click",
        (e) => {

          e.preventDefault();

          showMessage(
            "Terms and privacy policy links can be connected to your final legal pages.",
            "info"
          );

        }
      );

    });


  // ============================================================
  // AUTHENTICATION CHECK
  // ============================================================

  // If the user already has a valid session, send them to the dashboard.

  (async () => {

    const queryParams = new URLSearchParams(window.location.search);
    if (queryParams.get("oauth_error")) {
      showMessage("Google sign-in failed or was cancelled. Please try again.", "error");
      window.history.replaceState({}, document.title, window.location.pathname);
    }

    try {

      const result =
        await api("/api/auth/me");


      if (
        result.authenticated &&
        !window.location.search.includes(
          "reset=1"
        )
      ) {

        window.location.href =
          "dashboard.html";

      }

    } catch (_) {}

  })();


  // ============================================================
  // TESTIMONIAL ROTATOR
  // ============================================================

  const quotes =
    document.querySelectorAll(
      ".quote"
    );

  const dots =
    document.querySelectorAll(
      ".dots span"
    );


  let qIndex = 0;


  if (quotes.length > 1) {

    setInterval(() => {

      quotes[qIndex]
        ?.classList
        .remove("active");


      dots[qIndex]
        ?.classList
        .remove("active");


      qIndex =
        (qIndex + 1) %
        quotes.length;


      quotes[qIndex]
        ?.classList
        .add("active");


      dots[qIndex]
        ?.classList
        .add("active");


    }, 5000);

  }

})();