# Platform Template

Use this template when adding support for a new deployment platform.

## Directory Structure

Create a new directory under `deploy/`:

```
deploy/<platform-name>/
├── README.md              # Deployment guide (required)
├── <service-file>         # Init script or service file (if applicable)
└── <other-files>          # Platform-specific configs or scripts
```

## README.md Structure

Your platform README should include these sections:

### 1. Overview
Brief description of the platform and when to use it.

```markdown
# <Platform Name> Deployment

Deploy the ACK05 monitor on <platform description>.

## When to Use
- <Use case 1>
- <Use case 2>

## Prerequisites
- <Requirement 1>
- <Requirement 2>
```

### 2. Installation
Step-by-step installation instructions.

```markdown
## Installation

### Step 1: Install Dependencies
<Commands to install system packages>

### Step 2: Deploy Code
<Commands to copy/clone the repository>

### Step 3: Create Virtual Environment
<Commands to create Python venv and install requirements>

### Step 4: Configure Environment
<Commands to create and edit environment file>
```

### 3. Service Management
How to install and manage the service.

```markdown
## Service Management

### Install Service
<Commands to install init script/service file>

### Start/Stop/Restart
<Commands to control the service>

### Enable Auto-Start
<Commands to enable service at boot>

### View Logs
<Commands to view service logs>
```

### 4. Testing
How to verify the deployment works.

```markdown
## Testing

### Verify Service Status
<Command to check service is running>

### Test Relay Connection
<Command to test TCP connectivity to relay>

### Test Button Presses
<Instructions to press buttons and verify logs>

### Test Home Assistant Integration
<Instructions to verify HA actions are triggered>
```

### 5. Troubleshooting
Common issues and solutions.

```markdown
## Troubleshooting

| Issue | Solution |
|-------|----------|
| <Issue 1> | <Solution 1> |
| <Issue 2> | <Solution 2> |
```

### 6. Platform-Specific Notes
Any quirks or considerations unique to this platform.

```markdown
## Platform-Specific Notes
- <Note 1>
- <Note 2>
```

## Checklist

Before submitting your platform support:

- [ ] README.md follows the template structure
- [ ] All commands are tested and working
- [ ] Service file/init script is included (if applicable)
- [ ] Testing section includes verification commands
- [ ] Troubleshooting section covers common issues
- [ ] Platform is added to deploy/README.md comparison table
- [ ] Root README.md links to the new platform
- [ ] No hardcoded paths or credentials in examples

## Examples

See existing platforms for reference:
- [macOS](macos/README.md) - Manual process management
- [Proxmox Host](proxmox-host/README.md) - systemd service
- [Debian LXC](debian-lxc/README.md) - systemd in container
- [Alpine LXC](alpine-lxc/README.md) - OpenRC init script
- [Docker](docker/README.md) - Container deployment

## Naming Conventions

- Platform directory: lowercase, hyphenated (e.g., `debian-lxc`, `proxmox-host`)
- Service files: `<service-name>.<extension>` (e.g., `ack05-monitor.service`, `ack05-monitor.initd`)
- Log files: `/var/log/<service-name>.log`
- Environment file: `/etc/<service-name>.env`

## Testing Your Platform

Before committing:

1. Test on a fresh installation of the platform
2. Follow your README step-by-step
3. Verify all commands work as documented
4. Test service start/stop/restart
5. Test button presses trigger Home Assistant actions
6. Test logs are accessible and informative

## Submitting

When ready:

1. Commit your changes with a descriptive message
2. Update deploy/README.md to include your platform in the comparison table
3. Update root README.md to link to your platform
4. Test the entire workflow end-to-end
