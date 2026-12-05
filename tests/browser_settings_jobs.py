"""Wait for a real toolbar job, including a prompt failure result."""
from playwright.sync_api import expect


def expect_completion(page, message, *, timeout=300000):
    # Applying and HTTP submission set this caption synchronously. Once the
    # job is terminal, assert its actual message immediately rather than
    # spending the full build allowance waiting for a success that cannot occur.
    page.wait_for_function("""() => {
        const action = document.querySelector('#apply');
        return action && !['Applying…','Checking…'].includes(action.textContent);
    }""", timeout=timeout)
    expect(page.locator('#status')).to_have_text(message)
