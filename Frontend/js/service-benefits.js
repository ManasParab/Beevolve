const serviceDescriptions = {
  "resume-architect": "Extract resume content, get a recruiter audit, and export an ATS-ready resume.",
  "career-toolkit": "Build your resume, prepare for interviews, and keep notes in one workspace.",
  "portfolio-review": "Refine your portfolio story and present your work more clearly.",
  "career-roadmap": "Turn your career goals into a practical plan with clear next steps."
};

function renderServiceDescription(container, slug) {
  const description = serviceDescriptions[slug];
  if (description) container.textContent = description;
  container.hidden = !container.textContent.trim();
}
