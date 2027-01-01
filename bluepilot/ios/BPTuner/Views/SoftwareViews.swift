import SwiftUI

extension View {
    /// Puts a small orange mark in the navigation bar while the comma 3X isn't running the newest
    /// commit on its branch. Nothing is shown otherwise.
    func updateFlag(_ software: SoftwareCheck, action: @escaping () -> Void) -> some View {
        toolbar {
            if software.needsUpdate {
                ToolbarItem(placement: .topBarTrailing) {
                    Button(action: action) {
                        Image(systemName: "arrow.down.circle.fill")
                            .foregroundStyle(.orange)
                    }
                    .accessibilityLabel("comma 3X update available")
                }
            }
        }
    }
}

/// What the comma 3X is running and how that compares with GitHub.
struct SoftwareSection: View {
    let software: SoftwareCheck

    var body: some View {
        if let identity = software.identity {
            Section {
                HStack(spacing: 12) {
                    Image(systemName: symbol)
                        .foregroundStyle(tint)
                        .frame(width: 22)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(title)
                        Text(detail(identity))
                            .font(.footnote.monospaced())
                            .foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 8)
                    if software.isChecking {
                        ProgressView()
                    } else {
                        Button("Check Again", systemImage: "arrow.clockwise") {
                            Task { await software.check(force: true) }
                        }
                        .labelStyle(.iconOnly)
                        .buttonStyle(.borderless)
                    }
                }
            } header: {
                Text("comma 3X software")
            } footer: {
                if let note {
                    Text(note)
                }
            }
        }
    }

    private var symbol: String {
        switch software.verdict {
        case .behind?, .notOnGitHub?: "arrow.down.circle.fill"
        case .upToDate?: "checkmark.circle.fill"
        case .ahead?: "arrow.up.circle"
        case nil: "questionmark.circle"
        }
    }

    private var tint: Color {
        switch software.verdict {
        case .behind?, .notOnGitHub?: .orange
        case .upToDate?: .green
        case .ahead?, nil: .secondary
        }
    }

    private var title: String {
        switch software.verdict {
        case .upToDate?: "Up to date"
        case .behind(let count)?: count == 1 ? "Update available, 1 commit behind" : "Update available, \(count) commits behind"
        case .ahead?: "Newer than GitHub"
        case .notOnGitHub?: "Doesn't match GitHub"
        case nil: software.isChecking ? "Checking GitHub…" : "Not compared with GitHub"
        }
    }

    private func detail(_ identity: DeviceIdentity) -> String {
        let repository = identity.branch.flatMap { GitHubSource(remote: identity.remote, branch: $0)?.repository }
        let version = [identity.branch, identity.shortCommit].compactMap { $0 }.joined(separator: " ")
        return [repository, version.isEmpty ? nil : version].compactMap { $0 }.joined(separator: "\n")
    }

    private var note: String? {
        if let problem = software.problem { return problem }
        switch software.verdict {
        case .behind?:
            return "To update, turn the car off and open Settings → Software on the comma 3X."
        case .notOnGitHub?:
            return "The comma 3X is running a commit that isn't on GitHub. Updating replaces it with the newest one on its branch."
        case .upToDate?, .ahead?, nil:
            return nil
        }
    }
}
