function revealLegalSection() {
  if (["#privacy", "#terms"].includes(location.hash)) {
    document.getElementById(location.hash.slice(1)).open = true;
  }
}
window.addEventListener("hashchange", revealLegalSection);
revealLegalSection();
