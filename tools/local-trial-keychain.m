#import <Foundation/Foundation.h>
#import <Security/Security.h>
#include <bsm/libbsm.h>
#include <errno.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#ifndef SAFECODE_TRIAL_SIGNER_SHA1
#error Set the dedicated local trial signing certificate fingerprint.
#endif

static BOOL verifyCaller(void) {
    audit_token_t token;
    socklen_t length = sizeof(token);
    if (getsockopt(STDOUT_FILENO, SOL_LOCAL, LOCAL_PEERTOKEN, &token, &length) ||
        length != sizeof(token) || audit_token_to_pid(token) != getppid() ||
        audit_token_to_euid(token) != geteuid()) {
        return NO;
    }
    NSData *audit = [NSData dataWithBytes:&token length:sizeof(token)];
    NSDictionary *attributes = @{(__bridge NSString *)kSecGuestAttributeAudit: audit};
    SecCodeRef caller = NULL;
    if (SecCodeCopyGuestWithAttributes(NULL, (__bridge CFDictionaryRef)attributes, kSecCSDefaultFlags, &caller) != errSecSuccess) {
        return NO;
    }
    const char *rule = "identifier \"org.safecode.desktop\" and certificate leaf = H\"" SAFECODE_TRIAL_SIGNER_SHA1 "\"";
    NSString *requirementText = [NSString stringWithUTF8String:rule];
    SecRequirementRef requirement = NULL;
    BOOL valid = SecRequirementCreateWithString((__bridge CFStringRef)requirementText, kSecCSDefaultFlags, &requirement) == errSecSuccess &&
        SecCodeCheckValidity(caller, kSecCSDefaultFlags, requirement) == errSecSuccess;
    CFDictionaryRef signingInfo = NULL;
    if (valid && SecCodeCopySigningInformation(caller, kSecCSSigningInformation, &signingInfo) == errSecSuccess) {
        NSDictionary *info = (__bridge NSDictionary *)signingInfo;
        NSNumber *flags = info[(__bridge id)kSecCodeInfoFlags];
        NSDictionary *entitlements = info[(__bridge id)kSecCodeInfoEntitlementsDict];
        valid = (flags.unsignedIntValue & kSecCodeSignatureRuntime) != 0 &&
            ![entitlements[@"com.apple.security.get-task-allow"] boolValue] &&
            ![entitlements[@"com.apple.security.cs.disable-library-validation"] boolValue] &&
            ![entitlements[@"com.apple.security.cs.allow-dyld-environment-variables"] boolValue];
    } else {
        valid = NO;
    }
    if (signingInfo) CFRelease(signingInfo);
    if (requirement) CFRelease(requirement);
    CFRelease(caller);
    return valid;
}

int main(int argc, char *argv[]) {
    @autoreleasepool {
        if (argc != 2 || !verifyCaller()) return 77;
        if (!strcmp(argv[1], "--quiet")) {
            if (SecKeychainSetUserInteractionAllowed(false) != errSecSuccess) return 77;
        } else if (strcmp(argv[1], "--interactive")) {
            return 77;
        }
        NSDictionary *query = @{
            (__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
            (__bridge id)kSecAttrService: @"org.safecode.desktop",
            (__bridge id)kSecAttrAccount: @"local-encryption-v1",
            (__bridge id)kSecReturnData: @YES,
            (__bridge id)kSecMatchLimit: (__bridge id)kSecMatchLimitOne,
        };
        CFTypeRef value = NULL;
        OSStatus status = SecItemCopyMatching((__bridge CFDictionaryRef)query, &value);
        if (status == errSecItemNotFound) return 66;
        if (status != errSecSuccess) return 77;
        NSData *data = CFBridgingRelease(value);
        if (![data isKindOfClass:[NSData class]] || data.length != 32) return 77;
        size_t offset = 0;
        while (offset < data.length) {
            ssize_t count = write(STDOUT_FILENO, (const char *)data.bytes + offset, data.length - offset);
            if (count < 0 && errno == EINTR) continue;
            if (count <= 0) return 77;
            offset += (size_t)count;
        }
        return 0;
    }
}
