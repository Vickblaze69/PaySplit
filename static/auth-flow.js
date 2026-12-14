
(() => {
  const $ = (selector) => document.querySelector(selector);

  const screens = [
    '#auth-login-screen',
    '#auth-register-screen',
    '#auth-code-screen',
    '#auth-welcome-screen',
    '#auth-reset-password-screen'
  ];

  const auth = { email: '', name: '' };

  function showScreen(id) {
    screens.forEach((selector) => {
      $(selector)?.classList.toggle('is-active', selector === id);
    });

    const heading = $(id + ' h1');
    if (heading) heading.focus?.();
  }

  function setFeedback(id, message, kind = 'error') {
    const element = $(id);
    if (!element) return;

    element.textContent = message;
    element.classList.toggle('is-success', kind === 'success');
  }

  async function postJson(url, data) {
    const response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data)
    });

    let payload = {};

    try {
      payload = await response.json();
    } catch {
      // Handle invalid or empty responses below.
    }

    if (!response.ok) {
      throw new Error(
        payload.error || 'Unable to complete this step. Please try again.'
      );
    }

    return payload;
  }

  // LOGIN
  $('#auth-login-form')?.addEventListener('submit', async (event) => {
    event.preventDefault();

    if (!event.currentTarget.reportValidity()) return;

    setFeedback('#login-feedback', '');

    const submit = event.currentTarget.querySelector('[type="submit"]');
    submit.disabled = true;

    try {
      await postJson('/api/auth/login', {
        email: $('#auth-login-email').value.trim(),
        password: $('#auth-login-password').value,
        remember: $('#auth-remember').checked
      });

      window.location.assign('/dashboard');
    } catch (error) {
      setFeedback('#login-feedback', error.message);
    } finally {
      submit.disabled = false;
    }
  });

  // REGISTRATION
  $('#auth-register-form')?.addEventListener('submit', async (event) => {
    event.preventDefault();

    if (!event.currentTarget.reportValidity()) return;

    setFeedback('#register-feedback', '');

    const first = $('#auth-first-name').value.trim();
    const last = $('#auth-last-name').value.trim();
    const email = $('#auth-register-email').value.trim();
    const phone = $('#auth-register-phone').value.trim();

    const submit = event.currentTarget.querySelector('[type="submit"]');
    submit.disabled = true;

    try {
      const result = await postJson('/api/auth/register', {
        name: `${first} ${last}`.trim(),
        email,
        phone,
        password: $('#auth-register-password').value
      });

      auth.email = email;
      auth.name = result.user?.name || `${first} ${last}`.trim();

      $('#code-recipient').textContent = email;
      $('#auth-code').value = '';

      setFeedback('#code-feedback', '');

      setFeedback(
        '#resend-status',
        'A verification code has been sent. Check your inbox and spam folder.',
        'success'
      );

      showScreen('#auth-code-screen');
      $('#auth-code').focus();
    } catch (error) {
      setFeedback('#register-feedback', error.message);
    } finally {
      submit.disabled = false;
    }
  });

  // EMAIL VERIFICATION
  $('#auth-code-form')?.addEventListener('submit', async (event) => {
    event.preventDefault();

    const token = $('#auth-code').value.replace(/\s+/g, '');

    if (!/^\d{6}$/.test(token)) {
      setFeedback('#code-feedback', 'Enter the 6-digit code from your email.');
      return;
    }

    const submit = event.currentTarget.querySelector('[type="submit"]');
    submit.disabled = true;

    setFeedback('#code-feedback', '');

    try {
      await postJson('/api/auth/verify', {
        email: auth.email,
        token
      });

      $('#welcome-heading').textContent =
        `Welcome to PaySplit, ${auth.name.split(/\s+/)[0] || 'there'}`;

      showScreen('#auth-welcome-screen');
    } catch (error) {
      setFeedback('#code-feedback', error.message);
    } finally {
      submit.disabled = false;
    }
  });

  $('#auth-code')?.addEventListener('input', (event) => {
    event.currentTarget.value =
      event.currentTarget.value.replace(/\D/g, '').slice(0, 6);
  });

  // RESEND VERIFICATION CODE
  $('#resend-code')?.addEventListener('click', async () => {
    const button = $('#resend-code');
    button.disabled = true;

    setFeedback('#resend-status', '');

    try {
      const result = await postJson('/api/auth/resend', {
        email: auth.email || $('#auth-register-email')?.value.trim()
      });

      setFeedback('#resend-status', result.message, 'success');
    } catch (error) {
      setFeedback('#resend-status', error.message);
    } finally {
      button.disabled = false;
    }
  });

  // REQUEST PASSWORD RECOVERY EMAIL
  $('#forgot-password')?.addEventListener('click', async () => {
    const email = $('#auth-login-email').value.trim();

    if (!email) {
      setFeedback(
        '#password-reset-note',
        'Enter your email address above first.'
      );
      return;
    }

    const button = $('#forgot-password');
    button.disabled = true;

    setFeedback('#password-reset-note', '');

    try {
      const result = await postJson('/api/auth/password-reset', { email });

      setFeedback('#password-reset-note', result.message, 'success');
    } catch (error) {
      setFeedback('#password-reset-note', error.message);
    } finally {
      button.disabled = false;
    }
  });

  // PASSWORD RECOVERY: VERIFY THE TOKEN FROM THE EMAIL LINK
  async function initialisePasswordRecovery() {
    const params = new URLSearchParams(
      window.location.hash.substring(1)
    );

    const accessToken = params.get('access_token');
    const recoveryType = params.get('type');

    const isResetPage =
      window.location.pathname === '/auth/reset-password';

    if (!isResetPage && recoveryType !== 'recovery') return;

    showScreen('#auth-reset-password-screen');

    if (!accessToken || recoveryType !== 'recovery') {
      setFeedback(
        '#reset-password-feedback',
        'Open the latest password recovery link from your email.'
      );
      return;
    }

    setFeedback('#reset-password-feedback', 'Verifying your recovery link...');

    try {
      await postJson('/api/auth/password-recovery-session', {
        access_token: accessToken
      });

      // Remove the recovery token from the browser address.
      window.history.replaceState(
        null,
        '',
        window.location.pathname + window.location.search
      );

      setFeedback(
        '#reset-password-feedback',
        'Recovery link verified. You can now choose a new password.',
        'success'
      );

      $('#auth-new-password')?.focus();
    } catch (error) {
      setFeedback('#reset-password-feedback', error.message);
    }
  }

  // SAVE NEW PASSWORD
  $('#auth-reset-password-form')?.addEventListener('submit', async (event) => {
    event.preventDefault();

    if (!event.currentTarget.reportValidity()) return;

    const newPassword = $('#auth-new-password').value;
    const confirmPassword = $('#auth-confirm-password').value;

    if (newPassword.length < 8) {
      setFeedback(
        '#reset-password-feedback',
        'Your password must contain at least 8 characters.'
      );
      return;
    }

    if (newPassword !== confirmPassword) {
      setFeedback(
        '#reset-password-feedback',
        'Your passwords do not match.'
      );
      return;
    }

    const submit = event.currentTarget.querySelector('[type="submit"]');
    submit.disabled = true;

    setFeedback('#reset-password-feedback', 'Updating your password...');

    try {
      const result = await postJson('/api/auth/password-recovery', {
        new_password: newPassword
      });

      $('#auth-new-password').value = '';
      $('#auth-confirm-password').value = '';

      setFeedback(
        '#reset-password-feedback',
        result.message || 'Password updated successfully. You can now sign in.',
        'success'
      );
    } catch (error) {
      setFeedback('#reset-password-feedback', error.message);
    } finally {
      submit.disabled = false;
    }
  });

  // STARTUP
  initialisePasswordRecovery();
})();
