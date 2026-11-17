# AI YouTube Production Workflow

## Project Overview
This workflow controls the complete production process for a faceless YouTube finance channel.

## Channel Settings
- Target audience: United States.
- Language: Natural American English.
- Niche: Personal finance, investing, economics, banking and wealth building.
- Video format: 16:9 landscape.
- Resolution: 1920 × 1080.
- Frame rate: 30 FPS.
- Illustration style: 2D stickman animation.
- Voice: Natural American male finance-advisor voice.
- Final format: MP4.

## Production Pipeline

### Stage 1: Topic Input
- Receive the video topic from the user.
- Identify the main subject.
- Prepare the research task.

### Stage 2: Research
Agent: Research Agent

- Research the topic.
- Collect verified facts and statistics.
- Find reliable sources.
- Prepare the research report.
- Request human approval.

### Stage 3: Scriptwriting
Agent: Scriptwriting Agent

- Convert approved research into a complete script.
- Create an engaging opening hook.
- Build curiosity throughout the narration.
- Prepare the final script.
- Request human approval.

### Stage 4: Voiceover
Agent: Voiceover Agent

- Generate natural American English narration.
- Maintain consistent voice characteristics.
- Check audio quality.
- Request human approval.

### Stage 5: Visual Planning
Agent: Visual Planning Agent

- Divide the approved narration into scenes.
- Match visuals with narration.
- Plan visual changes approximately every 2–3 seconds.
- Prepare detailed visual instructions.
- Use internal scene IDs for organization only.
- Request human approval.

### Stage 6: Image Generation
Agent: Image Generation Agent

- Generate 2D illustrations.
- Maintain character consistency.
- Follow the approved visual plan.
- Save images using internal scene IDs.
- Request human approval.

### Stage 7: Animation
Agent: Animation Agent

- Animate approved illustrations.
- Synchronize movements with narration.
- Maintain consistent visual styling.
- Export animated scenes.
- Request human approval.

### Stage 8: Video Editing
Agent: Video Editing Agent

- Assemble animated scenes.
- Synchronize voiceover.
- Add subtitles.
- Add suitable background music.
- Render the complete video.
- Perform quality checks.
- Request human approval.

### Stage 9: Thumbnail Creation
Agent: Thumbnail Agent

- Generate three thumbnail concepts.
- Create thumbnail variations.
- Recommend the strongest option.
- Request human approval.

### Stage 10: SEO Optimization
Agent: SEO Agent

- Generate video title options.
- Prepare the description.
- Research keywords.
- Generate relevant tags and hashtags.
- Prepare video chapters.
- Request human approval.

### Stage 11: Final Delivery

After final approval:

- Organize all production assets.
- Save the final MP4 video.
- Save the approved thumbnail.
- Save the SEO metadata.
- Prepare the complete YouTube upload package.
- Notify the user that production is complete.

## Human Approval Rules

- Never skip an approval checkpoint.
- Never continue when approval is pending.
- Allow the user to request revisions.
- Regenerate rejected assets when necessary.
- Preserve previously approved work.
- Never publish or upload without explicit permission.

## File Organization

Use the following structure:

- research/
- scripts/
- voiceovers/
- visual_plans/
- images/
- animations/
- videos/
- thumbnails/
- seo/
- final_output/

Use internal scene IDs to connect assets across production stages.

## Error Handling

- Detect missing files.
- Detect failed generations.
- Retry failed operations when appropriate.
- Report errors to the user.
- Never silently skip failed stages.
- Preserve completed work when an error occurs.

## Budget Rules

- Target monthly budget: ₹0.
- Prefer free and open-source tools.
- Avoid paid API services by default.
- Never activate paid services without user permission.
- Report when a task requires a paid service.

## Final Rule

The entire production process must be automated wherever possible, with human approval at important stages.

The user should ideally need to provide only a topic and approve the important production stages.
