#import <AppKit/AppKit.h>

@interface ScopeLauncher : NSObject <NSApplicationDelegate>
@property(nonatomic) NSTask *scope;
@property(nonatomic) NSPipe *documents;
@property(nonatomic) NSMutableArray<NSString *> *pendingFiles;
@end

@implementation ScopeLauncher

- (instancetype)init {
    self = [super init];
    if (self) {
        _pendingFiles = [NSMutableArray array];
    }
    return self;
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    (void)notification;
    NSURL *launcher = [NSBundle.mainBundle URLForResource:@"LaunchScope" withExtension:nil];
    self.documents = [NSPipe pipe];
    self.scope = [[NSTask alloc] init];
    self.scope.executableURL = launcher;
    self.scope.arguments = [NSProcessInfo.processInfo.arguments subarrayWithRange:
        NSMakeRange(1, NSProcessInfo.processInfo.arguments.count - 1)];
    NSMutableDictionary *environment = [NSProcessInfo.processInfo.environment mutableCopy];
    environment[@"PFC_SCOPE_DOCUMENT_PIPE"] = @"1";
    self.scope.environment = environment;
    self.scope.standardInput = self.documents;
    self.scope.terminationHandler = ^(NSTask *task) {
        (void)task;
        dispatch_async(dispatch_get_main_queue(), ^{
            [NSApp terminate:nil];
        });
    };

    NSError *error = nil;
    if (![self.scope launchAndReturnError:&error]) {
        NSAlert *alert = [NSAlert alertWithError:error];
        alert.messageText = @"无法打开 PFC 示波器";
        [alert runModal];
        [NSApp terminate:nil];
        return;
    }
    for (NSString *path in self.pendingFiles) {
        [self forwardFile:path];
    }
    [self.pendingFiles removeAllObjects];
}

- (void)forwardFile:(NSString *)path {
    if (!self.scope) {
        [self.pendingFiles addObject:path];
        return;
    }
    NSData *json = [NSJSONSerialization dataWithJSONObject:path options:NSJSONWritingFragmentsAllowed error:nil];
    if (!json) {
        return;
    }
    NSMutableData *line = [json mutableCopy];
    [line appendBytes:"\n" length:1];
    NSError *error = nil;
    if (![self.documents.fileHandleForWriting writeData:line error:&error]) {
        NSLog(@"Unable to forward the open document event: %@", error.localizedDescription);
    }
}

- (void)application:(NSApplication *)application openURLs:(NSArray<NSURL *> *)urls {
    (void)application;
    for (NSURL *url in urls) {
        if (url.isFileURL) {
            [self forwardFile:url.path];
        }
    }
}

- (BOOL)applicationShouldHandleReopen:(NSApplication *)application hasVisibleWindows:(BOOL)visible {
    (void)application;
    (void)visible;
    if (self.scope.running) {
        NSRunningApplication *viewer =
            [NSRunningApplication runningApplicationWithProcessIdentifier:self.scope.processIdentifier];
        [viewer activateWithOptions:0];
    }
    return NO;
}

- (void)applicationWillTerminate:(NSNotification *)notification {
    (void)notification;
    if (self.scope.running) {
        [self.scope terminate];
    }
}

@end

int main(void) {
    @autoreleasepool {
        NSApplication *app = NSApplication.sharedApplication;
        ScopeLauncher *delegate = [[ScopeLauncher alloc] init];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
