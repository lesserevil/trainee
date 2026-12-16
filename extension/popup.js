// Popup for the trainee bridge: one button that tells the running trainee
// session that the human is finished with the course.
const status = document.getElementById("status");

// Show the loaded version so a human can tell the extension was updated.
document.getElementById("version").textContent =
  `v${chrome.runtime.getManifest().version}`;

document.getElementById("finish").addEventListener("click", async () => {
  try {
    const reply = await chrome.runtime.sendMessage({ type: "trainee-stop" });
    status.textContent =
      reply && reply.sent ? "Finish request sent." : "trainee is not connected.";
  } catch (error) {
    status.textContent = "Could not reach the extension worker.";
  }
});
